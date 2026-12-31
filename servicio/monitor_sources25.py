"""Descubre los candidatos y confirma el estado solo con los proveedores autorizados."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import urllib.parse as parse
import xml.etree.ElementTree as ET

from feed import clean, reject
from monitor_store25 import Denied, fetch, request

CATALOG = Path(__file__).with_name("monitor25.json")
YT = re.compile(r"yt_[A-Za-z0-9_-]{11}")
FB = re.compile(r"fb_[0-9]{5,30}")
SIGNAL = re.compile(r"src_[0-9a-f]{32}")
CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
TTL = 12 * 60_000

def sources(path=CATALOG):
    out={}
    for src in json.loads(path.read_text("utf-8")):
        sid=src["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",sid) or sid in out or reject(src):
            raise Denied("Registro de fuentes no válido")
        if src["platform"]=="youtube" and not CHANNEL.fullmatch(src["accountId"]):
            raise Denied("Falta identificar un canal")
        if src["platform"] in ("hls","radio"):
            # Las únicas señales son URL públicas completas aprobadas en el servidor.
            u=parse.urlsplit(src["url"])
            if u.scheme!="https" or u.query or u.fragment or u.username or u.password or u.port or not re.fullmatch(
                    r"[a-z0-9.-]+\.[a-z]{2,}",u.hostname or ""):
                raise Denied("Dirección de señal no permitida")
            src["streamId"]="src_"+hashlib.sha256(src["url"].encode()).hexdigest()[:32]
        out[sid]=src
    return out

def ms(v):
    if not v:
        return 0
    try:
        if str(v).isdigit():
            return int(v)*1000
        t=datetime.fromisoformat(str(v).replace("Z","+00:00"))
        return int(t.timestamp()*1000) if t.tzinfo else 0
    except (ValueError,TypeError,OverflowError):
        return 0

def image(url,domain):
    try:
        p=parse.urlsplit(url)
        ok=(p.hostname or "").endswith("."+domain)
        if p.scheme=="https" and ok and not (p.username or p.password or p.port or p.fragment or p.query):
            return url[:1500]
    except ValueError:
        pass
    return ""

def record(src,now,status,**kwargs):
    return {**{k:src.get(k,"") for k in ("source","platform","country","region","church","zone","pastor","missionary","language")},
            "sourceId":src["id"],"origin":"auto","title":src["source"],"url":src["url"],
            "description":"","category":src.get("category",""),"image":"","featured":False,
            "startedAt":0,"endedAt":0,"scheduledAt":0,"status":status,
            "verifiedAt":now,"expiresAt":now+TTL if status=="live" else 0,**kwargs}

def youtube(src,item,now):
    meta=item.get("snippet",{})
    details=item.get("liveStreamingDetails",{})
    status=item.get("status",{})
    original=str(item.get("id",""))
    if (not YT.fullmatch("yt_"+original) or meta.get("channelId")!=src["accountId"]
            or status.get("privacyStatus")!="public" or reject(item)):
        return None
    start=ms(details.get("actualStartTime"))
    end=ms(details.get("actualEndTime"))
    scheduled=ms(details.get("scheduledStartTime"))
    indicator=meta.get("liveBroadcastContent")
    if end:
        state="recorded" if status.get("uploadStatus")=="processed" else "ended"
    elif indicator=="live" and 0<start<=now:
        state="live"
    elif indicator=="upcoming" and not start:
        state="scheduled"
    elif start:
        state="interrupted"
    else:
        return None
    title=clean(meta.get("title"),180)
    if not title:
        return None
    thumbs=meta.get("thumbnails",{})
    pic=next((image(thumbs.get(q,{}).get("url",""),"ytimg.com") for q in
              ("high","medium","default") if thumbs.get(q,{}).get("url")),"")
    url="https://www.youtube.com/watch?v="+original
    return record(src,now,state,title=title,description=clean(meta.get("description"),1200),url=url,
                  image=pic,externalId=original,author=clean(meta.get("channelTitle"),100),
                  scheduledAt=scheduled,startedAt=start,endedAt=end,embedAllowed=status.get("embeddable") is True,
                  recording=url if state=="recorded" else "")

def facebook(src,item,now):
    orig=str(item.get("id",""))
    if (not FB.fullmatch("fb_"+orig) or str(item.get("from",{}).get("id"))!=src["accountId"]
            or item.get("is_published") is not True or reject(item)):
        return None
    status={"LIVE":"live","SCHEDULED_LIVE":"scheduled","LIVE_STOPPED":"ended","PROCESSING":"ended",
            "VOD":"recorded","SCHEDULED_CANCELED":"cancelled","SCHEDULED_EXPIRED":"cancelled"}.get(
                str(item.get("live_status","")).upper())
    if not status:
        return None
    title=clean(item.get("title") or item.get("description"),180)
    if not title:
        return None
    url=f'https://www.facebook.com/{src["accountId"]}/videos/{orig}/'
    return record(src,now,status,title=title,url=url,externalId=orig,description=clean(item.get("description"),1200),
                  image=image(item.get("picture",""),"fbcdn.net"),author=clean(item["from"].get("name"),100),
                  recording=url if status=="recorded" else "")

def atomic_ids(src,xml):
    if re.search(br"<!DOCTYPE|<!ENTITY",xml,re.I):
        raise Denied("XML no permitido")
    try:
        root=ET.fromstring(xml)
    except ET.ParseError:
        raise Denied("Atom no válido") from None
    result=[]
    for e in root.findall("{*}entry"):
        if e.findtext("{*}channelId")!=src["accountId"]:
            continue
        key="yt_"+str(e.findtext("{*}videoId",""))
        if YT.fullmatch(key):
            result.append(key)
    return result

def yt_query(key,endpoint,**params):
    url="https://www.googleapis.com/youtube/v3/"+endpoint+"?"+parse.urlencode(params)
    doc=request(url,{"X-Goog-Api-Key":key})
    if not isinstance(doc,dict) or not isinstance(doc.get("items"),list):
        raise Denied("No se recibió una lista de YouTube")
    return doc["items"]

def yt_candidates(src,key):
    channel=src["accountId"]
    try:
        ids=atomic_ids(src,fetch("https://www.youtube.com/feeds/videos.xml?channel_id="+channel,cap=600_000))
        if ids:
            return ids[:12]
    except Denied:
        pass
    # Cuando Atom no está disponible, consultar la lista oficial de subidas.
    rows=yt_query(key,"channels",id=channel,part="contentDetails")
    found=next((r for r in rows if r.get("id")==channel),{})
    uploads=found.get("contentDetails",{}).get("relatedPlaylists",{}).get("uploads")
    if not uploads:
        raise Denied("Sin lista de subidas de YouTube")
    rows=yt_query(key,"playlistItems",playlistId=uploads,maxResults=12,part="contentDetails")
    ids=["yt_"+r.get("contentDetails",{}).get("videoId","") for r in rows]
    return [k for k in ids if YT.fullmatch(k)]

def yt_details(key,ids):
    return yt_query(key,"videos",part="snippet,status,liveStreamingDetails",
                    id=",".join(k[3:] for k in ids),
                    fields="items(id,snippet(channelId,channelTitle,title,description,thumbnails,liveBroadcastContent),status(privacyStatus,embeddable,uploadStatus),liveStreamingDetails(actualStartTime,actualEndTime,scheduledStartTime))")

def fb_details(token,key):
    if not FB.fullmatch(key):
        raise Denied("Vídeo no válido")
    fields="id,from{id,name},title,description,is_published,live_status,picture"
    return request("https://graph.facebook.com/v27.0/"+key[3:]+"?"+parse.urlencode({"fields":fields}),
                   {"Authorization":"Bearer "+token})

def hls_probe(src,prior,now):
    # No seguir listas maestras, redirecciones, claves ni enlaces de segmentos.
    text=fetch(src["url"],cap=250_000).decode("utf8","replace").strip()
    if not text.startswith("#EXTM3U") or "#EXTINF:" not in text or "#EXT-X-STREAM-INF:" in text:
        raise Denied("Se requiere una lista HLS de medios")
    if "#EXT-X-ENDLIST" in text or "#EXT-X-PLAYLIST-TYPE:VOD" in text:
        return {"status":"ended","verifiedAt":now},None
    n=re.search(r"^#EXT-X-MEDIA-SEQUENCE:(\d+)\s*$",text,re.M)
    if not n:
        raise Denied("Falta secuencia HLS")
    sequence=int(n[1])
    advanced=0<now-prior.get("verifiedAt",0)<=TTL and 0<=prior.get("sequence",-1)<sequence
    probe={"sequence":sequence,"status":"live" if advanced else "pending","verifiedAt":now}
    return probe,record(src,now,"live",externalId=src["streamId"]) if advanced else None
