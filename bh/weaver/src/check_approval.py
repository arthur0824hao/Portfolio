"""Runtime registry: every check/gate is selected by an Arthur approval receipt."""
from __future__ import annotations
import pathlib,json
from .core import Boundary,obj
P=pathlib.Path

def registry(root=None):
 p=P(root or P(__file__).resolve().parents[1])/'config/APPROVED-CHECKS.json'
 v=obj(p,{}) or {}
 if v.get('schema')!='bh/arthur-approved-check-registry/v1':raise Boundary('ARTHUR_APPROVAL_REGISTRY')
 return v

def require(check_id,root=None):
 v=registry(root);row=(v.get('checks') or {}).get(check_id)
 if not isinstance(row,dict) or row.get('state')!='APPROVED':raise Boundary('ARTHUR_APPROVAL_REQUIRED',check_id)
 return row

def gate(check_id,code,detail=None,root=None):
 row=require(check_id,root)
 return {'state':'GATE','gate':code,'detail':detail,'approval_id':row.get('approval_id'),'check_id':check_id}
