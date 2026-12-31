"""Conector REST con identidad Firebase restringida por las reglas de Firestore."""
from datetime import datetime, timezone
import json
import re
import urllib.request
import urllib.error
import urllib.parse

PROJECT = "mmm-guinea-ecuatorial"
ROOT = f"projects/{PROJECT}/databases/(default)/documents"
BASE = "https://firestore.googleapis.com/v1/" + ROOT
IDENT = re.compile(r"[A-Za-z0-9._-]{1,128}")

class Denied(Exception):
    """Un rechazo no se convierte en una lista vacía de transmisiones."""

class Race(Exception):
    """Otro trabajador o administrador actualizó el documento mientras se leía."""

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Denied("Redirección no admitida")

def fetch(url, headers=None, data=None, cap=2_000_000):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise Denied("Solo HTTPS")
    req = urllib.request.Request(url, headers=headers or {}, data=data)
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=12) as f:
            doc = f.read(cap+1)
            if f.status != 200 or len(doc)>cap:
                raise Denied("Respuesta no válida")
            return doc
    except urllib.error.HTTPError as err:
        raise Denied("HTTP " + str(err.code)) from None
    except (ValueError, OSError) as err:
        raise Denied("Conexión no disponible") from None

def request(url, headers=None, data=None):
    try:
        obj = json.loads(fetch(url, headers, data))
        if not isinstance(obj,(list,dict)):
            raise ValueError()
        return obj
    except ValueError:
        raise Denied("JSON no válido") from None

def encode(v):
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, list):
        return {"arrayValue": {"values": [encode(a) for a in v]}}
    if isinstance(v, datetime):
        return {"timestampValue": v.astimezone(timezone.utc).isoformat().replace("+00:00","Z")}
    if v is None:
        return {"nullValue": None}
    raise TypeError(type(v).__name__)

def decode(v):
    k, val = next(iter(v.items()))
    if k=="integerValue":
        return int(val)
    if k=="arrayValue":
        return [decode(a) for a in val.get("values",[])]
    if k=="mapValue":
        return {key:decode(a) for key,a in val.get("fields",{}).items()}
    if k=="timestampValue":
        return datetime.fromisoformat(val.replace("Z","+00:00"))
    return val

def trusted(path):
    parts=path.split("/")
    if len(parts)!=2 or any(not IDENT.fullmatch(p) or p in (".","..") for p in parts):
        raise Denied("Ruta de documento no válida")
    return ROOT + "/" + path

class Firestore:
    """Las escrituras que forman una publicación se confirman juntas con precondiciones."""
    def __init__(self, token):
        if not isinstance(token,str) or not token:
            raise Denied("Se requiere sesión de Firebase")
        self.headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"}
        self.cache={}
        self.versions={}

    def allowed(self,uid,action):
        # La regla comprueba los derechos del solicitante sin revelar su perfil.
        # La ruta es virtual. Nunca se crea ni se actualiza este documento.
        if not isinstance(uid,str) or not IDENT.fullmatch(uid) or uid in (".",".."):
            return False
        if action not in {"notify","cancel","publish","publish-feature","publish-schedule","publish-feature-schedule"}:
            return False
        endpoint=BASE+"/permisosMonitor25/"+uid+"/acciones/"+action
        try:
            request(endpoint,self.headers)
        except Denied as ex:
            if str(ex)=="HTTP 404":
                return True
            if str(ex)=="HTTP 403":
                return False
            raise
        raise Denied("Respuesta inesperada en la ruta virtual")

    def remember(self, doc):
        path=doc["name"].removeprefix(ROOT+"/")
        if trusted(path)!=doc["name"]:
            raise Denied("Proyecto inesperado")
        self.versions[path]=doc["updateTime"]
        self.cache[path]={k:decode(v) for k,v in doc.get("fields",{}).items()}
        return path.split("/")[1], self.cache[path]

    def post(self, method, payload):
        return request(BASE+":"+method,self.headers,json.dumps(payload).encode())

    def get(self,path):
        if path not in self.cache:
            try:
                self.remember(request("https://firestore.googleapis.com/v1/"+trusted(path),self.headers))
            except Denied as e:
                if str(e)!="HTTP 404":
                    raise
                self.cache[path]=None
        return self.cache[path]

    def scan(self,collection,key=None,value=None,limit=40):
        q={"from":[{"collectionId":collection}],"limit":limit}
        if key:
            q["where"]={"fieldFilter":{"field":{"fieldPath":key},
                "op":"IN" if isinstance(value,list) else "EQUAL","value":encode(value)}}
        return dict(self.remember(row["document"]) for row in self.post("runQuery",{"structuredQuery":q})
                    if "document" in row)

    def commit(self, changes):
        writes=[]
        for path,fields in changes.items():
            old=self.get(path)
            if old==fields:
                continue
            pre={"exists":False} if old is None else {"updateTime":self.versions[path]}
            item={k:encode(v) for k,v in fields.items()}
            writes.append({"update":{"name":trusted(path),"fields":item},"currentDocument":pre})
        if not writes:
            return
        try:
            result=self.post("commit",{"writes":writes})
        except Denied as err:
            if str(err) in ("HTTP 409","HTTP 412"):
                raise Race() from None
            raise
        for op,done in zip(writes,result["writeResults"],strict=True):
            path=op["update"]["name"].removeprefix(ROOT+"/")
            self.cache[path]=changes[path]
            self.versions[path]=done["updateTime"]
