import json
from types import SimpleNamespace
import pytest
from KingdeeReceiptUploader.ocr.rules import _rule_candidates, _enrich_bank_counterparty_roles
from KingdeeReceiptUploader.bank_final_receipts import validate_bank_analysis_rules, BankFinalReceiptError, source_values
from KingdeeReceiptUploader.receipts_ocr import bank_amount_snapshot


@pytest.mark.parametrize('catalog,direction,expected', [(True,'outflow',True),(False,'outflow',False),(True,'inflow',False)])
def test_generic_transfer_requires_matching_catalog_identity(tmp_path, catalog, direction, expected):
    p=tmp_path/'meta.json';p.write_text('{}')
    artifact=SimpleNamespace(metadata_path=p,text='跨行转账',source_folder='bank')
    item={'path':'bank/pay.json','businessType':'付供应商款','matchRules':{
        'sourceFolders':['bank'],'anyKeywords':['付供应商款'],'flowDirections':['outflow'],
        'counterpartyRoles':['supplier'],'defaultForSource':True,'defaultRequiresCatalogRole':True}}
    values={'counterpartyName':'测试供应商有限公司','flowDirection':direction}
    context={'dynamicItemClassCatalog':[{'itemClassId':5,'items':[{'id':'123','name':values['counterpartyName']}]}] if catalog else []}
    values=_enrich_bank_counterparty_roles(context,values)
    selected,_=_rule_candidates([item],artifact,values)
    assert bool(selected)==expected


def test_fee_validation_uses_company_template_and_rejects_wrong_account(tmp_path):
    p=tmp_path/'fee.json'
    p.write_text(json.dumps({'businessType':'银行手续费','entries':[
        {'dc':1,'accountSelector':{'number':'560303'}},{'dc':-1,'accountSelector':{'numberFrom':'source.bankAccountNumber'}}]}))
    record={'transactionAmount':'12.30','statementAmount':'12.30','amountSource':'bank_statement.ourCreditAmount',
        'amountValidated':True,'ourCreditAmount':'12.30','flowDirection':'outflow','remark':'手续费',
        'bankAccountNumber':'100206','counterpartyName':'测试银行'}
    analysis={'templatePath':'fee.json','selectionMode':'bank_fee_remark','remark':'手续费',
        'bankSourceAmounts':bank_amount_snapshot(source_values(record)),
        'extractedFields':{k:record[k] for k in ('transactionAmount','amountSource','amountValidated')},
        'bankTransactionDate':'2026-09-01','filledEntries':[
            {'dc':1,'accountNumber':'560303','amount':'12.30','explanation':'手续费'},
            {'dc':-1,'accountNumber':'100206','accountName':'银行存款','amount':'12.30','explanation':'手续费 2026-09-01'}]}
    validate_bank_analysis_rules(record,analysis,template_root=tmp_path)
    analysis['filledEntries'][0]['accountNumber']='220201'
    with pytest.raises(BankFinalReceiptError,match='560303'):
        validate_bank_analysis_rules(record,analysis,template_root=tmp_path)
