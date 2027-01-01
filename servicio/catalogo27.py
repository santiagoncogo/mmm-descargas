"""Índice público de referencias. No descarga vídeos, modifica Firestore ni envía avisos."""
import datetime as dt
import html
import json
import os
import re
import urllib.parse
from pathlib import Path
from monitor_store25 import request, Denied
from feed import configure, reject

HERE = Path(__file__).resolve().parent
BASE, DELTA, STATE = map(Path, ('historial27.json', 'novedades27.json', 'estado28.json'))
UTC = dt.timezone.utc
YT_ID = re.compile(r'[A-Za-z0-9_-]{11}')
YOUTUBE = 'https://www.googleapis.com/youtube/v3/'
GRAPH = 'https://graph.facebook.com/v27.0/'
SOCIAL = {'instagram', 'tiktok', 'facebook'}
LIMITS = (11_990_000, 2_000_000)
ERRORS = (Denied, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, OSError)

def read(path):
    return json.loads(Path(path).read_bytes())

def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()

def iso(t):
    return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

def ms(s):
    return int(dt.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()*1000) if s else 0

def cadence(now):
    # El programador puede retrasar un trabajo. Separar la hora prevista de la observada.
    try:
        prior = read(STATE).get('checkedAt')
        if not isinstance(prior, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', prior):
            return {}
        elapsed = (ms(iso(now)) - ms(prior)) // 1000
        if elapsed < 0:
            return {}
        return dict(previousCheckedAt=prior, elapsedSeconds=elapsed, lateSeconds=max(0,elapsed - 300))
    except ERRORS:
        return {}

def duration(s):
    m = re.fullmatch(r'P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', s or '')
    return sum(int(v or 0)*k for v, k in zip(m.groups(), [86400, 3600, 60, 1])) if m else 0

def public(value, length=500):
    s = html.unescape(str(value or '')).strip()
    # No persistir enlaces firmados, claves de consulta ni cabeceras de autorización.
    s = re.sub(r'(?i)https?://\S*[?&](?:[a-z-]*token|access_token|sig(?:nature)?|key|auth|session|password|x-amz-signature)=\S+', '', s)
    s = re.sub(r'(?i)\b(?:bearer\s+|(?:access_token|api[_-]?key|password|secret)=)\S+', '', s)
    return s[:length].strip()

def rows(data):
    if not data:
        return {}
    if not ms(data['updatedAt']) or not all(isinstance(data[k], list) for k in ('history','items')):
        raise Denied('Índice no válido')
    return {x['id']: x for k in ('history','items') for x in data[k]}

def split(records):
    history = sorted((d for d in records if d.get('startedAt')), key=lambda x: -x['startedAt'])
    items = sorted((d for d in records if not d.get('startedAt')), key=lambda x: x['date'], reverse=True)
    return dict(history=history, items=items)

def short(d):
    return d.get('type') in ('short','reel')

def category(title, live=False):
    patterns = [('Convenciones', 'convenci[oó]n'), ('Cultos', 'culto'), ('Campañas', 'campaña'),
                ('Entrevistas', 'entrevista'), ('Predicaciones', 'predicaci[oó]n|serm[oó]n'),
                ('Conferencias', 'conferencia'), ('Misiones', 'misioner'), ('Evangelización', 'evangeliza'),
                ('Musicales', 'alabanza|musical|himno'), ('Iglesias', 'iglesia'), ('Pastores', 'pastor')]
    return next((name for name, pat in patterns if re.search(pat, title, re.I)),
                'Transmisiones' if live else 'Vídeos')

def metadata(src, uid, title, desc, url, date, author, kind='reel'):
    if not 0 < ms(date) <= int(dt.datetime.now(UTC).timestamp()*1000):
        raise Denied('Fecha original no válida')
    return dict(id=uid, platform=src['platform'], sourceId=src['id'], source=src['source'],
                title=public(title), description=public(desc,5000 if kind in ('short','reel') else 340),
                author=public(author,120) or src['source'], url=url, date=date,
                region=src['region'], country=src['country'], category=category(title), type=kind)

def sources():
    # Los datos del monitor son la lista de canales verificados. El directorio publicado
    # permite enumerar además las cuentas sociales, aunque aún no haya permiso.
    result = {s['id']: s for s in read(HERE/'monitor25.json')
              if s['platform'] in SOCIAL | {'youtube'} and not reject(s)}
    path = Path('fuentes23.json')
    if path.is_file():
        for row in read(path)['sources']:
            platform = str(row.get('platform','')).lower()
            sid = row.get('id','')
            if platform not in SOCIAL or not re.fullmatch(r'[\w.-]{1,96}',sid) or row.get('enabled') is False or reject(row):
                continue
            src = dict(id=sid, platform=platform, accountId=str(row.get('accountId') or ''),
                       source=public(row.get('name'),100), country=public(row.get('country'),60),
                       region={'nacional':'GQ','africa':'AF'}.get(row.get('scope'),'INT'))
            if src['source']:
                result.setdefault(sid,src)
    return result

def social(src, config):
    """Sólo campos públicos y cuentas con permiso específico para el proveedor."""
    p, sid, owner = src['platform'], src['id'], src['accountId']
    tokens = config.get(p) or {}
    token = tokens.get(owner) if p=='facebook' else tokens.get(sid)
    if not isinstance(token,str) or not token or (p!='tiktok' and not re.fullmatch(r'\d{5,30}',owner)):
        return None
    head = {'Authorization':'Bearer '+token}
    if p=='tiktok':
        if not re.fullmatch(r'@[\w.]{1,32}',owner):
            return None
        head['Content-Type']='application/json'
        data=request('https://open.tiktokapis.com/v2/video/list/?fields=id,create_time,title,video_description,share_url',head,b'{"max_count":20}')
        if data.get('error',{}).get('code')!='ok':
            raise Denied('Proveedor sin acceso')
        records=data['data']['videos']
    else:
        route, fields = ('video_reels','id,from{id,name},is_published,created_time,title,description,embeddable') if p=='facebook' else (
                         'media','id,owner,username,caption,media_product_type,permalink,timestamp')
        data=request(GRAPH+owner+'/'+route+'?'+urllib.parse.urlencode(dict(fields=fields,limit=20)),head)
        records=data['data']
    if not isinstance(records,list):
        raise Denied('Lista de vídeos no válida')
    result=[]
    for v in records:
        if reject(v):
            continue
        ident=str(v['id'])
        if p=='facebook':
            if not re.fullmatch(r'\d{5,30}',ident) or str(v['from']['id'])!=owner or v.get('is_published') is not True:
                continue
            url='https://www.facebook.com/reel/'+ident+'/'
            desc=v.get('description','')
            item=metadata(src,'fb_'+ident,v.get('title') or desc,desc,url,v['created_time'],v['from'].get('name'))
            item['embeddable']=v.get('embeddable') is True
        elif p=='instagram':
            if v.get('media_product_type')!='REELS' or str(v['owner']['id'])!=owner:
                continue
            m=re.fullmatch(r'https://(?:www\.)?instagram\.com/reels?/([\w-]{5,32})/?',v['permalink'])
            if not m:
                continue
            url='https://www.instagram.com/reel/'+m[1]+'/'
            item=metadata(src,'ig_'+m[1],v.get('caption'),v.get('caption'),url,v['timestamp'],v.get('username'))
        else:
            if not re.fullmatch(r'\d{5,30}',ident):
                continue
            url='https://www.tiktok.com/'+owner+'/video/'+ident
            if v['share_url'].split('?',1)[0].rstrip('/')!=url:
                continue
            date=iso(dt.datetime.fromtimestamp(int(v['create_time']),UTC))
            item=metadata(src,'tt_'+ident,v.get('title') or v.get('video_description'),v.get('video_description'),url,date,owner)
        if item['title']:
            result.append(item)
    return result

def youtube(v, channels, shorts):
    i=v['id']
    s,st,cd,live=v['snippet'],v['status'],v['contentDetails'],v.get('liveStreamingDetails',{})
    c=s['channelId']
    title=public(s['title'])
    desc=public(s.get('description'),5000)
    if c not in channels or st['privacyStatus']!='public' or reject([i,title,desc,s.get('channelTitle','')]):
        return None
    if st['uploadStatus']!='processed' or s.get('liveBroadcastContent') in ('live','upcoming'):
        return None
    sec=duration(cd.get('duration'))
    t0,t1=ms(live.get('actualStartTime')),ms(live.get('actualEndTime'))
    if live and not 0<t0<t1:
        return None
    thumb=next((s['thumbnails'][k]['url'] for k in ('high','medium','default') if k in s.get('thumbnails',{})),'')
    if not title or not re.fullmatch(r'https://(?:i\d?\.ytimg\.com|img\.youtube\.com)/[\w/.-]+',thumb):
        raise Denied('Miniatura o título no válido')
    clip=not t0 and (i in shorts or (0<sec<=180 and bool(re.search(r'#shorts?\b',title+' '+desc,re.I))))
    compatible=not t0 and 0<sec<=60
    src=channels[c]
    area=cd.get('regionRestriction',{})
    ok=(st.get('embeddable') is True and not cd.get('contentRating',{}).get('ytRating')
        and 'GQ' not in area.get('blocked',[]) and 'GQ' in area.get('allowed',['GQ']))
    url='https://www.youtube.com/'+('shorts/' if clip else 'watch?v=')+i
    item=metadata(src,'yt_'+i,title,desc,url,s['publishedAt'],s.get('channelTitle'),'short' if clip else 'reel' if compatible else 'video')
    item.update(image=thumb, duration=sec, embeddable=ok, church='Central de Malabo' if src['id']=='yt-malabo' else '',
                pastor='',missionary='Digna Eribe' if i=='vKI30xkMkrU' else '',category=category(title,bool(t0)))
    if t0:
        item.pop('type')
        item.update(startedAt=t0, endedAt=t1, status='recorded' if ok else 'unavailable')
    if re.search(r'convenci[oó]n(?: nacional)?(?: en)? #?[áa]frica\b',title,re.I):
        item['category']='Convenciones'
        if re.search('Guinea Ecuatorial',title,re.I):
            item.update(region='GQ',country='GQ')
        elif item['region']=='INT':
            item['region']='AF'
        who=re.search(r'\|\s*(Rev\. [A-Za-zñÑÁÉÍÓÚáéíóú ]{6,60})$',title)
        if who:
            item['pastor']=who[1].strip()
    return item

def run(config):
    configure(config.get('bloqueos') or [])
    registry = sources()
    channels = {s['accountId']:s for s in registry.values() if s['platform']=='youtube'}
    seeds = read(HERE/'ids27.json')
    key = config.get('youtube')
    started=dt.datetime.now(UTC)
    snapshot=read(BASE) if BASE.exists() else {}
    prior=read(DELTA) if DELTA.exists() else {}
    if prior and prior.get('baseAt')!=snapshot.get('updatedAt'):
        raise Denied('La base y la actualización no coinciden')
    rebuild=not snapshot or os.getenv('REINDEX')=='true'
    old=rows(snapshot)
    current={**old, **rows(prior)}
    for ident in prior.get('removed',[]):
        current.pop(ident,None)
    previous=current.copy()
    reports={s['id']:dict(id=s['id'],name=s['source'],platform=s['platform'],status='pending')
             for s in registry.values()}
    seen={sid:set() for sid in reports}
    def error(src):
        reports[src['id']]['status']='error'
    cost=0
    def api(endpoint, **params):
        nonlocal cost
        if cost>=270:
            raise Denied('Presupuesto alcanzado')
        cost+=1
        data=request(YOUTUBE+endpoint+'?'+urllib.parse.urlencode(params),{'X-Goog-Api-Key':key})
        if not isinstance(data.get('items'),list) or data.get('error'):
            raise Denied('Lista incompleta')
        return data
    ids=dict.fromkeys(seeds['ids'] if rebuild and key else [])
    channel_for={}
    for account,src in channels.items():
        if not key:
            continue
        try:
            if not re.fullmatch(r'UC[\w-]{22}',account):
                raise Denied('Canal no válido')
            token=''
            # La lista pública de subidas se consulta una vez por canal, no por dispositivo.
            pages=(12 if src['region']=='GQ' else 46) if rebuild else 1
            for _ in range(pages):
                page=api('playlistItems',part='contentDetails',playlistId='UU'+account[2:],
                         maxResults=50 if rebuild else 10,pageToken=token)
                for entry in page['items']:
                    orig=entry['contentDetails']['videoId']
                    if YT_ID.fullmatch(orig):
                        ids[orig]=None
                        channel_for[orig]=src
                token=page.get('nextPageToken')
                if not token:
                    break
            reports[src['id']]['status']='ok'
        except ERRORS:
            error(src)
    # Una muestra rotatoria permite volver a comprobar visibilidad y restricciones
    # aunque la publicación haya dejado de formar parte de la primera página.
    known=sorted(k[3:] for k in previous if k.startswith('yt_') and YT_ID.fullmatch(k[3:]))
    if known and key:
        start=(int(started.timestamp())//300*10)%len(known)
        ids.update(dict.fromkeys((known+known)[start:start+10]))
    ids=[i for i in ids if YT_ID.fullmatch(i)]
    for j in range(0,len(ids),50):
        part=ids[j:j+50]
        try:
            data=api('videos',part='snippet,status,contentDetails,liveStreamingDetails',id=','.join(part),maxResults=50)
            found={v['id']:v for v in data['items']}
            if not found or not set(found)<=set(part):
                raise Denied('Respuesta incompleta')
        except ERRORS:
            for src in channels.values():
                if any(channel_for.get(i)==src for i in part):
                    error(src)
            if not any(i in channel_for for i in part):
                for src in channels.values():
                    error(src)
            continue
        for i in part:
            uid='yt_'+i
            if i not in found:
                # La API ya no confirma acceso público. Conservar sólo la referencia
                # histórica, sin miniatura remota ni reproducción.
                if uid in current:
                    item={**current[uid], 'embeddable':False, 'image':'', 'unavailable':True}
                    if item.get('startedAt'):
                        item['status']='unavailable'
                    current[uid]=item
                continue
            try:
                item=youtube(found[i],channels,seeds['shorts'])
                if item is None:
                    current.pop(uid,None)
                    continue
                sid=item['sourceId']
                if (rebuild and uid not in previous and sid=='yt-bethel' and not item.get('startedAt')
                        and not short(item) and ms(iso(started))-ms(item['date'])>366*86400000):
                    continue
                if i in channel_for:
                    seen[sid].add(uid)
                current[uid]=item
            except ERRORS:
                src=channel_for.get(i) or channels.get(found[i].get('snippet',{}).get('channelId'))
                if src:
                    error(src)
    for sid,src in registry.items():
        if src['platform'] not in SOCIAL:
            continue
        try:
            records=social(src,config)
            if records is None:
                continue
            reports[sid]['status']='ok'
            for item in records:
                current[item['id']]=item
                seen[sid].add(item['id'])
        except ERRORS:
            error(src)
    for sid,report in reports.items():
        if report['status']=='ok':
            report['recent']=len(seen[sid])
    now=dt.datetime.now(UTC)
    stamp=iso(now)
    # El delta siempre se refiere a la última base completa. Una reconstrucción
    # parcial nunca sustituye el historial por la página más reciente del canal.
    files={}
    if current:
        obj=dict(baseAt=snapshot.get('updatedAt'),removed=sorted(set(old)-set(current)),
                 **split([v for k,v in current.items() if old.get(k)!=v]))
        update=encoded(dict(updatedAt=stamp,**obj))
        if rebuild or len(set(current)-set(old))>600 or len(update)>LIMITS[1]:
            full=encoded(dict(updatedAt=stamp,**split(current.values())))
            if len(full)>LIMITS[0]:
                raise Denied('Se requiere compactación')
            files[BASE]=full
            files[DELTA]=encoded(dict(baseAt=stamp,updatedAt=stamp,history=[],items=[],removed=[]))
        elif obj!={k:v for k,v in prior.items() if k!='updatedAt'}:
            files[DELTA]=update
    elif previous:
        raise Denied('Revisión vacía inesperada')
    clips={k for k,v in current.items() if short(v)}
    before=set(previous)
    status=dict(checkedAt=stamp,nextCheck=iso(now+dt.timedelta(minutes=5)),sources=list(reports.values()),
                shorts=len(clips),newShorts=len(clips-before),newItems=len(set(current)-set(previous)),
                total=len(current),errors=sum(r['status']=='error' for r in reports.values()))
    status.update(cadence(now))
    files[STATE]=encoded(status)
    if len(files[STATE])>500_000:
        raise Denied('Informe excesivo')
    for path,content in files.items():
        path.write_bytes(content)
    print('Consultas YouTube',cost,'Registros',len(current),'Cortos',len(clips),'Errores',status['errors'])
    return status

if __name__=='__main__':
    try:
        run(json.loads(os.environ.pop('MMM_DIRECTOS_CONFIG','{}')))
    except ERRORS:
        raise SystemExit('No se confirmó la integridad del catálogo. Se conserva la edición anterior.') from None
