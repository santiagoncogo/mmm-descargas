"""Avisos individuales de actividad. Solo --publish permite la entrega."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

from feed import clean, configure, reject
from monitor25 import sign_in
from monitor_store25 import BASE, ROOT, PROJECT, Denied, decode, encode, request

ID = re.compile(r"[A-Za-z0-9]{20}")
ITEM = re.compile(r"(?!__.*__$)[A-Za-z0-9_-]{1,96}")
DEVICE = re.compile(r"[0-9a-f]{32}")
UID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TOKEN = re.compile(r"[a-zA-Z0-9_.:=-]{32,4096}")
LINK = re.compile(r"#(?:(?:ficha|directos)/[A-Za-z0-9_-]+|(?:multimedia|musicales|galeria|transmisiones|eventos|audio|audios|colecciones|prensa17|reels|publicaciones|redaccion23|noticias|historia)(?:\?[A-Za-z0-9_.%=&+~-]+)?)")
HIDDEN = re.compile(r"(?:[?&](?:q|email|token|password)=|%40)",re.I)
FLAGS = {"valoraciones":"ratings","comentarios":"comments","resenas":"reviews",
         "respuestas":"replies","reacciones":"reactions"}
REACTIONS = {"meGusta":"Me gusta","meEncanta":"Me encanta","bendice":"Me bendice",
             "celebro":"Celebro","amen":"Amén","gracias":"Agradecimiento"}
ZONE = ZoneInfo("Africa/Malabo")
WINDOW = timedelta(minutes=20)
ENDPOINT = "https://fcm.googleapis.com/v1/projects/" + PROJECT + "/messages:send"


def string(v):
    return v if isinstance(v,str) else ""


def short(v,n):
    # Medir unidades UTF-16 para respetar el límite del cliente Android.
    s=clean(v,n)
    return s.encode("utf-16-le")[:n*2].decode("utf-16-le","ignore")


def person(data):
    name=short(data.get("name"),90)
    if ID.fullmatch(string(data.get("slug"))) and name and not re.search(r"[@0-9]",name):
        return name
    return "Miembro MMM"


class Inbox:
    """Todas las lecturas utilizan el ID token restringido del monitor."""
    def __init__(self,db):
        self.db=db
        self.cache={}

    def query(self,col,q):
        result=self.db.post("runQuery",{"structuredQuery":{"from":[{"collectionId":col}],**q}})
        for item in result:
            doc=item.get("document")
            if doc:
                key=doc["name"].removeprefix(ROOT+"/"+col+"/")
                if "/" in key or not key:
                    raise Denied("Ruta inesperada")
                yield key,{k:decode(v) for k,v in doc.get("fields",{}).items()}

    def events(self,col,since):
        return self.query(col,{"where":{"fieldFilter":{"field":{"fieldPath":"at"},
            "op":"GREATER_THAN_OR_EQUAL","value":encode(since)}},
            "orderBy":[{"field":{"fieldPath":"at"},"direction":"DESCENDING"}],"limit":25})

    def devices(self):
        q={"orderBy":[{"field":{"fieldPath":"__name__"},"direction":"ASCENDING"}],"limit":50}
        while True:
            page=list(self.query("dispositivos26",q))
            yield from page
            if len(page)<50:
                return
            q["startAt"]={"values":[{"referenceValue":ROOT+"/dispositivos26/"+page[-1][0]}],"before":False}

    def get(self,path):
        if path not in self.cache:
            try:
                doc=request(BASE+"/"+path,self.db.headers)
                if doc["name"]!=ROOT+"/"+path:
                    raise Denied("Ruta inesperada")
                self.cache[path]={k:decode(v) for k,v in doc.get("fields",{}).items()}
            except Denied as err:
                if str(err) not in {"HTTP 403","HTTP 404"}:
                    raise
                self.cache[path]=None
        return self.cache[path]

    def authorized(self,path):
        # Solo un 404 permite el envío: la regla se evalúa en una ruta virtual.
        if path not in self.cache:
            try:
                request(BASE+"/"+path,self.db.headers)
                self.cache[path]=False
            except Denied as err:
                if str(err) not in {"HTTP 403","HTTP 404"}:
                    raise
                self.cache[path]=str(err)=="HTTP 404"
        return self.cache[path]

    def claim(self,receipt):
        path="envios26/"+receipt
        if self.get(path) is not None:
            return False
        write={"update":{"name":ROOT+"/"+path,"fields":{}},
               "updateTransforms":[{"fieldPath":"at","setToServerValue":"REQUEST_TIME"}],
               "currentDocument":{"exists":False}}
        try:
            done=self.db.post("commit",{"writes":[write]})
        except Denied as err:
            if str(err) in {"HTTP 409","HTTP 412","HTTP 403"}:
                self.cache.pop(path,None)
                if self.get(path) is not None:
                    return False
            raise
        if not done.get("writeResults"):
            raise Denied("Reserva no confirmada")
        self.cache[path]=True
        return True


def owner(db,target,key):
    if not ID.fullmatch(string(key)):
        return ""
    return string((db.get(f"autor20/{target}/notas/{key}") or {}).get("uid"))


def activity(db,col,key,v,now):
    """Resuelve la señal contra el documento actual, sin copiar mensajes privados."""
    when=v.get("at")
    if not ID.fullmatch(key) or not isinstance(when,datetime) or not now-WINDOW<=when<=now:
        return None
    target="press20-"+key if col=="reacciones26" else string(v.get("target"))
    if not ITEM.fullmatch(target):
        return None
    path=string(v.get("hash"))
    author=sender=parent=tag=slug=title=""
    if target.startswith("press20-"):
        pid=target[8:]
        if not ID.fullmatch(pid):
            return None
        post=db.get("prensa17/"+pid)
        if not post or post.get("estado")!="published":
            return None
        path="#prensa17?id="+pid
        author=string(post.get("author"))
        title=short(post.get("title"),155)
    elif path.startswith("#prensa17"):
        return None
    if len(path)>320 or not LINK.fullmatch(path) or HIDDEN.search(path):
        return None
    if col=="actividad26":
        current=db.get(f"valor24/{target}/publicas/{key}")
        if not current or any(current.get(k)!=v.get(k) for k in ("at","stars","slug","name")):
            return None
        stars=current.get("stars")
        if type(stars) is not int or not 1<=stars<=5:
            return None
        category,label,event="valoraciones","Nueva valoración","aviso-valor26-"+key
        slug=string(current.get("slug"))
        title=title or short(v.get("title"),155)
        detail=person(current)+" · "+str(stars)+(" estrella" if stars==1 else " estrellas")
    elif col=="actividad164":
        note=db.get(f"opiniones164/{target}/comentarios/{key}")
        if not note or note.get("at")!=when or reject(note.get("text","")):
            return None
        sender=owner(db,target,key)
        if not UID.fullmatch(sender):
            return None
        tag=string(note.get("tag"))
        slug=string(note.get("slug"))
        kind=note.get("kind","review")
        if kind=="reply":
            category,label="respuestas","Nueva respuesta"
            parent=owner(db,target,note.get("parent"))
        elif kind=="comment":
            category,label="comentarios","Nuevo comentario"
        elif kind=="review":
            category,label="resenas","Nueva reseña"
        else:
            return None
        event="nota20-"+key
        detail=person(note)
    else:
        action=REACTIONS.get(v.get("key"))
        if not action or not author:
            return None
        slug=string(v.get("slug"))
        category,label,event="reacciones","Nueva reacción","r20-"+key
        detail=person(v)+" · "+action
    if reject([title,detail,path]):
        return None
    body=" · ".join(s for s in (detail,title,when.astimezone(ZONE).strftime("%d/%m/%Y, %H:%M:%S")) if s)
    return {"key":key,"at":when,"target":target,"sender":sender,"parent":parent,"author":author,
            "blocked":[s for s in (tag,"slug-"+slug if slug else "") if s],
            "data":{"category":category,"title":label,"body":short(body,296),"tag":event,"hash":path,
                    "when":str(int(when.timestamp()*1000))}}


def recipient(db,d,e):
    uid=string(d.get("uid"))
    p=d.get("prefs")
    if not UID.fullmatch(uid) or not isinstance(p,dict) or not TOKEN.fullmatch(string(d.get("token"))):
        return False
    if d.get("platform") not in ("web","android") or not isinstance(d.get("at"),datetime) or d["at"]>e["at"]:
        return False
    category=e["data"]["category"]
    if p.get("enabled") is not True or p.get(FLAGS[category]) is not True:
        return False
    if not all(isinstance(p.get(k),list) for k in ("blocked","quiet","targets","sent","own")):
        return False
    if uid==e["sender"] or e["target"] in p["quiet"] or any(t in p["blocked"] for t in e["blocked"]):
        return False
    if category=="reacciones" and uid!=e["author"]:
        return False
    if e["key"] in (p["own"] if category=="valoraciones" else p["sent"]):
        return False
    direct=uid in (e["author"],e["parent"]) or e["target"] in p["targets"]
    if not direct and p.get("admin") is not True:
        return False
    if not db.authorized("permisoPush26/"+uid+"/tipo/"+("cuenta" if direct else "moderacion")):
        return False
    if category=="valoraciones":
        return db.authorized(f"ajenoPush26/{e['target']}/cuentas/{uid}/evento/{e['key']}")
    return True


def send(access,data,token):
    payload={"message":{"token":token,"data":data,
             "android":{"priority":"HIGH","ttl":"900s"},"webpush":{"headers":{"TTL":"900"}}}}
    result=request(ENDPOINT,{"Authorization":"Bearer "+access,"Content-Type":"application/json"},
                   json.dumps(payload,ensure_ascii=False).encode("utf-8"))
    if not result.get("name","").startswith("projects/"+PROJECT+"/messages/"):
        raise Denied("Entrega no confirmada")


def cycle(db,access,now=None):
    now=now or datetime.now(timezone.utc)
    events=[]
    result={"events":0,"reserved":0,"sent":0,"failed":0}
    for col in ("actividad26","actividad164","reacciones26"):
        for key,v in db.events(col,now-WINDOW):
            event=activity(db,col,key,v,now)
            if event:
                events.append(event)
    result["events"]=len(events)
    if not events:
        return result
    for device,d in db.devices():
        if not DEVICE.fullmatch(device):
            continue
        for e in events:
            if not recipient(db,d,e):
                continue
            data={**e["data"],"uid":d["uid"],"device":device}
            # Una valoración modificada conserva el identificador y solo actualiza la campana.
            stamp=data["when"] if data["category"]=="reacciones" else ""
            receipt=hashlib.sha256(("|".join((device,data["tag"],stamp))).encode()).hexdigest()
            if not db.claim(receipt):
                continue
            result["reserved"]+=1
            try:
                send(access,data,d["token"])
                result["sent"]+=1
            except Denied:
                # No repetir un POST ambiguo que FCM podría haber aceptado.
                result["failed"]+=1
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish",action="store_true")
    args=parser.parse_args()
    if not args.publish:
        return 0
    try:
        access=os.environ.pop("MMM_SEND_TOKEN","")
        config=json.loads(os.environ.pop("MMM_DIRECTOS_CONFIG","{}"))
        if not access.strip():
            raise Denied("Falta autorización temporal")
        configure(config.get("bloqueos") or [])
        db=Inbox(sign_in(config))
        config.clear()
        result=cycle(db,access)
        print("Eventos vigentes",result["events"],"Reservas",result["reserved"],
              "Confirmaciones de FCM",result["sent"],"Sin confirmar",result["failed"])
        return 1 if result["failed"] else 0
    except Exception:
        print("No se completó la comprobación de avisos individuales.",file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main())
