from __future__ import annotations
import sqlite3
import pytest
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository,StrategyConflictError
from backend.strategy_v2.domain.node_registry import NodeDefinition,NodeRegistry,NodeResult
def lit(v): return {"type":"literal","value":v}
def feature(k): return {"type":"feature","key":k}
def op(n,*a): return {"type":"operator","op":n,"args":list(a)}
def test_checker_collects_node_feature_timeframe_dependencies():
 e=op("AND",{"type":"node","node_id":"indicator.macd_hist.gt","version":1,"params":{"threshold":0}},op("GT",feature("kdj_j"),lit(15)))
 r=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(e)
 assert r.valid and r.output_type=="boolean"
 assert r.node_dependencies==(("indicator.macd_hist.gt",1),)
 assert {"kdj_j","macd_hist"} <= set(r.feature_dependencies) and "15m" in r.required_timeframes
def test_checker_rejects_unknown_features_and_incompatible_types():
 c=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
 assert not c.validate(op("AND",feature("not_registered"),lit(True))).valid
 r=c.validate(op("GT",feature("market_regime"),lit(2)))
 assert not r.valid and any(i.code=="TYPE_MISMATCH" for i in r.issues)
def test_checker_rejects_unknown_node_versions_and_bad_params():
 c=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
 missing={"type":"node","node_id":"indicator.macd_hist.gt","version":99,"params":{}}
 assert any(i.code=="UNKNOWN_NODE_VERSION" for i in c.validate(missing).issues)
 bad={"type":"node","node_id":"indicator.kdj_j.lt","version":1,"params":{"threshold":"20"}}
 assert not c.validate(bad).valid
def test_immutable_versions_and_duplicate_content(tmp_path):
 repo=SQLiteStrategyRepository(str(tmp_path/"strategy.db"))
 expr=op("GT",feature("kdj_j"),lit(20)); c=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
 first=repo.create_asset(name="超跌反弹",strategy_type="buy",expression=expr,validation=c.validate(expr).as_dict())
 aid=first["asset_id"]; expr2=op("GT",feature("kdj_j"),lit(18))
 second=repo.create_version(aid,expression=expr2,validation=c.validate(expr2).as_dict())
 assert (first["version"],second["version"])==(1,2)
 assert first["parent_version"] is None and second["parent_version"]==1
 assert repo.get_version(aid,1)["expression"]==expr
 assert repo.get_version(aid,1)["dependencies"]["node_contract_manifest_hash"]==c.validate(expr).node_contract_manifest_hash
 assert repo.get_version(aid,1)["dependencies"]["node_contracts"]
 assert repo.get_version(aid,1)["dependencies"]["feature_contracts"]
 assert repo.get_version(aid,2)["dependencies"]["node_contract_manifest_hash"]==c.validate(expr2).node_contract_manifest_hash
 assert repo.get_version(aid,2)["dependencies"]["feature_contracts"]
 assert repo.list_assets(strategy_type="buy")[0]["asset_id"]==aid
 with pytest.raises(StrategyConflictError): repo.create_version(aid,expression=expr2,validation=c.validate(expr2).as_dict())
 with sqlite3.connect(repo.database_path) as db:
  with pytest.raises(sqlite3.IntegrityError): db.execute("UPDATE strategy_versions SET expression_json='{}' WHERE asset_id=? AND version=1",(aid,))
  with pytest.raises(sqlite3.IntegrityError): db.execute("DELETE FROM strategy_versions WHERE asset_id=? AND version=1",(aid,))
 assert len(repo.list_versions(aid))==2

def test_strategy_root_must_be_boolean_and_ast_fields_are_closed():
 c=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
 assert any(i.code=="ROOT_NOT_BOOLEAN" for i in c.validate(lit(42)).issues)
 invalid={"type":"feature","key":"kdj_j","python":"__import__('os')"}
 assert any(i.code=="UNKNOWN_FIELDS" for i in c.validate(invalid).issues)

def test_checker_rejects_missing_literal_payload():
 c=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
 report=c.validate({"type":"literal"})
 assert not report.valid and any(i.code=="MISSING_LITERAL_VALUE" for i in report.issues)

def test_checker_rejects_non_string_ast_kind_and_operator():
 c=ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
 assert not c.validate({"type":[]}).valid
 assert not c.validate({"type":"operator","op":[],"args":[]}).valid

def test_checker_validates_declared_node_input_types():
 registry=NodeRegistry()
 registry.register(NodeDefinition(node_id="test.string",version=1,title="字符串输入",category="test",
   parameter_schema={"type":"object","properties":{},"additionalProperties":False},
   output_type="boolean",required_features=("kdj_j",),feature_input_types={"kdj_j":"string"},
   evaluator=lambda features,params:NodeResult(matched=True)))
 report=ExpressionTypeChecker(registry).validate({"type":"node","node_id":"test.string","version":1,"params":{}})
 assert not report.valid and any(i.code=="NODE_INPUT_TYPE_MISMATCH" for i in report.issues)
