"""Ejecuta un ciclo del monitor de directos de MMM GE. Por defecto solo consulta datos del proveedor."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse as parse

from feed import clean, reject, configure
from monitor_sources25 import (YT, FB, SIGNAL, TTL, sources, youtube, facebook, hls_probe,
                               yt_candidates, yt_details, fb_details)
from monitor_store25 import Firestore, Denied, Race, request as api_request

PUBLIC="directos25/"
ORDERS="solicitudesDirectos25/"
QUEUE="avisosDirectos25/"
NOTICES="avisosEmitidos25/"
CONTROL="controlDirectos25/"
SOURCES="fuentesDirectos25/"
HOOKS="ganchosDirectos25/"
PROBES="sondasDirectos25/"
PENDING=("live","scheduled","interrupted")
FINAL=("ended","recorded","cancelled","unavailable")
HOUR=3600_000

def safe_cover(url):
    try:
        p=parse.urlsplit(url)
        if (p.scheme=="https" and p.hostname and not p.username and not p.password
                and not p.query and not p.fragment and not p.port and len(url)<1801):
            return url
    except (ValueError,TypeError):
        pass
    return ""

def authorized(db,uid,rights,now):
    if rights==["notify"]:
        action="notify"
    elif rights==["publish","edit","notify"]:
        action="cancel"
    elif rights[:2]==["publish","notify"] and set(rights[2:])<=set(("feature","schedule")):
        action="publish"+("-feature" if "feature" in rights else "")+("-schedule" if "schedule" in rights else "")
    else:
        return False
    return db.allowed(uid,action)

def matching_url(key,req):
    try:
        url=req.get("url","")
        p=parse.urlsplit(url)
        if p.scheme!="https" or p.port or p.username or p.password or p.fragment:
            return False
        host=p.hostname or ""
        if YT.fullmatch(key) and req.get("platform")=="youtube":
            if host=="youtu.be":
                return p.path.strip("/")==key[3:]
            if host not in ("youtube.com","www.youtube.com","m.youtube.com","music.youtube.com","www.youtube-nocookie.com"):
                return False
            if p.path.rstrip("/")=="/watch":
                return parse.parse_qs(p.query).get("v")==[key[3:]]
            return re.fullmatch(r"/(?:live|embed|shorts)/"+re.escape(key[3:])+"/?",p.path) is not None
        if FB.fullmatch(key) and req.get("platform")=="facebook":
            if host not in ("facebook.com","www.facebook.com","m.facebook.com","web.facebook.com"):
                return False
            return (parse.parse_qs(p.query).get("v")==[key[3:]] or
                re.search(r"/(?:videos|reel)/(?:[^/]+/)?"+key[3:]+"/?$",p.path) is not None)
        return bool(SIGNAL.fullmatch(key) and key=="src_"+hashlib.sha256(url.encode()).hexdigest()[:32])
    except (TypeError,ValueError):
        return False

def manual_fields(order):
    # No incluir en documentos públicos datos privados de la cuenta, roles o solicitudes.
    out={k:clean(order[k],n) for k,n in (("title",180),("description",1200),("church",120),
            ("zone",60),("pastor",120),("missionary",120),("language",30),("category",100))
            if order.get(k)}
    if safe_cover(order.get("image","")):
        out["image"]=order["image"]
    out.update(origin="manual",featured=order.get("featured") is True)
    return out

def dispatch(db,key,observed,now):
    """Concilia un ID. La publicación y su notificación son atómicas e idempotentes."""
    old=db.get(PUBLIC+key)
    if not old and (not observed or observed["status"] not in ("live","scheduled")):
        return
    request=db.get(ORDERS+key)
    waiting=request and request.get("status")=="pending"
    manual=bool(waiting and request.get("action")=="publish" and request.get("notify") is True)
    cancel=bool(waiting and request.get("action")=="cancel")
    notice=db.get(QUEUE+key)
    ask=bool(notice and notice.get("status")=="pending")
    emitted=db.get(NOTICES+key)
    patch={}
    if waiting:
        rights=["publish","notify"]
        if request.get("featured"):
            rights.append("feature")
        if request.get("scheduledAt"):
            rights.append("schedule")
        if cancel:
            rights=["publish","edit","notify"]
        if (not authorized(db,request.get("by"),rights,now) or reject(request)
                or not matching_url(key,request) or not (manual or cancel)):
            patch[ORDERS+key]={**request,"status":"error","error":"Publicación no autorizada."}
            manual=cancel=False
    if ask and (not authorized(db,notice.get("by"),["notify"],now) or reject(notice)):
        patch[QUEUE+key]={**notice,"status":"error","error":"Notificación no autorizada."}
        ask=False
    if old and old.get("status")=="cancelled" and not manual:
        observed=None
    if cancel:
        if old:
            patch[PUBLIC+key]={**old,"status":"cancelled","endedAt":now,"expiresAt":0}
        patch[ORDERS+key]={**request,"status":"cancelled","error":""}
        if ask:
            patch[QUEUE+key]={**notice,"status":"error","error":"Emisión cancelada."}
        if emitted:
            patch[NOTICES+key]={**emitted,"expiresAt":0}
        db.commit(patch)
        return
    if not observed:
        if manual:
            patch[ORDERS+key]={**request,"error":"Aún no se ha confirmado una señal pública autorizada."}
        if old and old.get("status")=="live" and old["expiresAt"]<=now:
            patch[PUBLIC+key]={**old,"status":"interrupted","expiresAt":0}
        if ask and (not old or old.get("status") in FINAL):
            patch[QUEUE+key]={**notice,"status":"error","error":"La emisión ya no está disponible."}
        db.commit(patch)
        return
    row={**(old or {}),**observed}
    if row["status"]=="live":
        if not row.get("startedAt") and old:
            row["startedAt"]=old.get("startedAt",0)
    if old and old.get("origin")=="manual" and request and request.get("status")=="published":
        row.update(manual_fields(request))
    if manual:
        row.update(manual_fields(request))
        if row["status"]=="live":
            patch[ORDERS+key]={**request,"status":"published","error":"","publishedAt":now}
        elif row["status"] in FINAL:
            patch[ORDERS+key]={**request,"status":"error","error":"La emisión ha concluido o no está disponible."}
        elif request.get("error"):
            patch[ORDERS+key]={**request,"error":""}
    if row["status"] in FINAL and not row.get("endedAt"):
        row["endedAt"]=(old or {}).get("endedAt") or now
    if row["status"]!="live" and old:
        # Los estados estables no provocan una escritura por ciclo.
        if {**row,"verifiedAt":old.get("verifiedAt")}==old and now-old.get("verifiedAt",0)<HOUR:
            row=old
    patch[PUBLIC+key]=row
    active=(row["status"]=="live" and now-TTL<=row.get("verifiedAt",0)<=now
            and row.get("expiresAt",0)>now and not row.get("endedAt") and not row.get("hidden"))
    if emitted:
        expires=min(row.get("expiresAt",0),emitted["sentAt"]+HOUR) if active else 0
        if expires!=emitted.get("expiresAt"):
            patch[NOTICES+key]={**emitted,"expiresAt":expires}
        if ask:
            patch[QUEUE+key]={**notice,"status":"sent","sentAt":emitted["sentAt"]}
    elif active and (manual or ask):
        desc=" · ".join(v for v in (row.get("title"),row.get("source"),row.get("country")) if v)
        title=clean(notice.get("title") if ask else "MMM Guinea Ecuatorial",100)
        body=clean(notice.get("body") if ask else "🔴 EN DIRECTO · "+desc,260)
        if not title or not body:
            if ask:
                patch[QUEUE+key]={**notice,"status":"error","error":"Aviso incompleto."}
        else:
            # El único documento público de aviso se crea con exists=false.
            patch[NOTICES+key]={"title":title,"body":body,"sentAt":now,
                                "expiresAt":row["expiresAt"],"image":row.get("image","")}
            audit=notice if ask else {"title":title,"body":body,"createdAt":datetime.fromtimestamp(now/1000,timezone.utc),
                                      "by":request["by"]}
            patch[QUEUE+key]={**audit,"status":"sent","sentAt":now,"error":""}
    elif ask and row["status"] in FINAL:
        patch[QUEUE+key]={**notice,"status":"error","error":"La emisión ha concluido."}
    db.commit(patch)

def discover(registry,targets,hooks,now,db,env):
    """Solo metadatos. Las URL de los usuarios nunca se consultan directamente."""
    observed={}
    status={}
    channels={}
    ytkey=env.get("MMM_YOUTUBE_KEY","")
    pagekeys=json.loads(env.get("MMM_FACEBOOK_PAGES") or "{}")
    ytids=[k for k in targets if YT.fullmatch(k)]
    for sid,src in registry.items():
        kind=src["platform"]
        if kind=="youtube":
            channels[src["accountId"]]=src
            if not ytkey:
                status[sid]=("permission","Falta autorización de YouTube Data API.")
                continue
            try:
                ytids.extend(yt_candidates(src,ytkey))
                status[sid]=("ok","")
            except Denied as e:
                status[sid]=("error",str(e))
        elif kind=="facebook":
            pid=src["accountId"]
            if not pid.isdigit() or not pagekeys.get(pid):
                status[sid]=("permission","Se requiere una página autorizada y un webhook de Meta.")
                continue
            status[sid]=("waiting","")
            for key in [k for k in targets if FB.fullmatch(k)][:16]:
                expected=hooks.get(key,{}).get("sourceId") or targets[key].get("sourceId")
                if expected and expected!=sid:
                    continue
                try:
                    item=fb_details(pagekeys[pid],key)
                    value=facebook(src,item,now)
                    if item.get("id")==key[3:] and value:
                        observed[key]=value
                        status[sid]=("ok","")
                except Denied as e:
                    status[sid]=("error",str(e))
        elif kind in ("hls","radio"):
            try:
                probe,stream=hls_probe(src,(db.get(PROBES+sid) if db else None) or {},now)
                if db:
                    db.commit({PROBES+sid:probe})
                key=src["streamId"]
                if stream:
                    observed[key]=stream
                elif probe["status"]=="ended" and targets.get(key,{}).get("status") in PENDING:
                    observed[key]={**targets[key],"status":"ended","endedAt":now,"verifiedAt":now,"expiresAt":0}
                status[sid]=("ok" if stream else probe["status"],"")
            except Denied as e:
                status[sid]=("error",str(e))
    ids=list(dict.fromkeys(ytids))[:150]
    for offset in range(0,len(ids),50) if ytkey and channels else ():
        batch=ids[offset:offset+50]
        try:
            rows=yt_details(ytkey,batch)
        except Denied as e:
            for src in channels.values():
                status[src["id"]]=("error",str(e))
            continue
        seen=set()
        for item in rows:
            key="yt_"+str(item.get("id",""))
            src=channels.get(item.get("snippet",{}).get("channelId"))
            if key not in batch or not src:
                continue
            row=youtube(src,item,now)
            if row:
                # Los vídeos antiguos no vinculados a una emisión conocida no
                # deben provocar lecturas de Firestore en cada comprobación.
                if key in targets or row["status"] in ("live","scheduled"):
                    observed[key]=row
                seen.add(key)
        for key in set(batch)-seen:
            current=targets.get(key,{})
            if current.get("status") in PENDING:
                observed[key]={**current,"status":"unavailable","verifiedAt":now,"expiresAt":0}
    return observed,status

def cycle(db=None,now=None,registry=None,env=None):
    now=now if now is not None else int(time.time()*1000)
    registry=registry if registry is not None else sources()
    targets={}
    hooks={}
    orders={}
    queue={}
    control={}
    if db:
        control=db.scan(CONTROL[:-1],limit=150)
        targets=db.scan(PUBLIC[:-1],"status",list(PENDING),limit=90)
        orders=db.scan(ORDERS[:-1],"status","pending")
        queue=db.scan(QUEUE[:-1],"status","pending")
        hooks=db.scan(HOOKS[:-1],"status","pending")
        for key in [*orders,*queue,*hooks]:
            targets.setdefault(key,{})
    enabled={sid:s for sid,s in registry.items() if control.get(sid,{}).get("enabled",True) is True}
    observed,report=discover(enabled,targets,hooks,now,db,os.environ if env is None else env)
    if db:
        for sid,src in registry.items():
            status,error=report.get(sid,("disabled",""))
            row={k:v for k,v in src.items() if k in ("platform","url","country","source","accountId","region")}
            row.update(status=status,error=error,verifiedAt=now if status in ("ok","error","pending","ended") else 0)
            prior=db.get(SOURCES+sid)
            if prior and {**row,"verifiedAt":prior.get("verifiedAt")}==prior and now-prior.get("verifiedAt",0)<900_000:
                continue
            db.commit({SOURCES+sid:row})
        for key in dict.fromkeys([*targets,*observed]):
            if not any(p.fullmatch(key) for p in (YT,FB,SIGNAL)):
                continue
            row=observed.get(key)
            old=targets.get(key) or db.get(PUBLIC+key) or {}
            if not row and old.get("sourceId") and old["sourceId"] not in enabled:
                row={**old,"status":"unavailable","verifiedAt":now,"expiresAt":0}
            if not old and (not row or row["status"] not in ("live","scheduled")):
                if key in orders:
                    req=orders[key]
                    if req.get("action")=="cancel":
                        if authorized(db,req.get("by"),["publish","edit","notify"],now):
                            db.commit({ORDERS+key:{**req,"status":"cancelled"}})
                        else:
                            db.commit({ORDERS+key:{**req,"status":"error","error":"Cancelación no autorizada."}})
                    elif row and row["status"] in FINAL:
                        db.commit({ORDERS+key:{**req,"status":"error","error":"Esta emisión ya ha finalizado."}})
                    else:
                        db.commit({ORDERS+key:{**req,"error":"Aún no se ha confirmado una señal pública autorizada."}})
                if key in queue:
                    db.commit({QUEUE+key:{**queue[key],"status":"error","error":"No hay emisión pública."}})
            elif old or row["status"] in ("live","scheduled"):
                dispatch(db,key,row,now)
            if key in hooks and (row or hooks[key].get("at",0)+HOUR<now):
                db.commit({HOOKS+key:{**hooks[key],"status":"processed" if row else "expired"}})
    return {"sources":report,"live":sum(r["status"]=="live" for r in observed.values()),
            "scheduled":sum(r["status"]=="scheduled" for r in observed.values()),"write":db is not None}

def sign_in(config):
    if not all(isinstance(config.get(k),str) and config[k] for k in ("apiKey","email","password")):
        raise Denied("Falta configuración de la cuenta técnica")
    url="https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?"+parse.urlencode({"key":config["apiKey"]})
    body={"email":config["email"],"password":config["password"],"returnSecureToken":True}
    session=api_request(url,{"Content-Type":"application/json"},json.dumps(body).encode())
    if not isinstance(session,dict) or not session.get("idToken") or not session.get("localId"):
        raise Denied("Sesión no confirmada")
    # La sesión debe pertenecer a la identidad técnica asociada a las reglas.
    if hashlib.sha256(session["localId"].encode()).hexdigest()!="16097defa531733b8b09786f1c74895d90f2d522c55e3af7c5b220e9acc5730f":
        raise Denied("Identidad técnica no válida")
    return Firestore(session["idToken"])

def providers(config):
    youtube_key=config.get("youtube") or ""
    pages=config.get("facebook") or {}
    if not isinstance(youtube_key,str) or not isinstance(pages,dict) or not all(
            re.fullmatch(r"[0-9]{5,30}",k) and isinstance(v,str) and v for k,v in pages.items()):
        raise Denied("Configuración de proveedores no válida")
    configure(config.get("bloqueos") or [])
    return {"MMM_YOUTUBE_KEY":youtube_key,"MMM_FACEBOOK_PAGES":json.dumps(pages)}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--publish",action="store_true",help="Tramitar las emisiones e instrucciones autorizadas.")
    args=p.parse_args()
    step="configuración"
    try:
        config=json.loads(os.environ.pop("MMM_DIRECTOS_CONFIG","{}"))
        env=providers(config)
        step="sesión de Firebase"
        db=sign_in(config) if args.publish else None
        config.clear()
        step="comprobación de emisiones"
        result=cycle(db,env=env)
        states=[s[0] for s in result["sources"].values()]
        # No exponer cuentas, URL, mensajes, respuestas de proveedor ni documentos.
        print("Fuentes consultadas:",states.count("ok"),
              "Pendientes de permiso:",states.count("permission"),
              "Con incidencia:",states.count("error"))
        if states.count("error") and not states.count("ok"):
            print("Los proveedores no han confirmado una consulta.",file=sys.stderr)
            return 1
    except Race:
        print("Una actualización concurrente requiere una nueva lectura.",file=sys.stderr)
        return 1
    except Exception as ex:
        status=str(ex) if isinstance(ex,Denied) and re.fullmatch(r"HTTP [0-9]{3}",str(ex)) else ""
        print("No se completó el paso de",step,status,file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    sys.exit(main())
