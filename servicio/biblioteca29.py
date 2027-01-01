"""Biblioteca 29. Solo metadatos públicos de los canales aprobados. Sin medios ni avisos."""
import datetime as dt
import json, os, re, time
from collections import Counter, deque
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from catalogo27 import (read, encoded, reject, configure, ERRORS, YOUTUBE, UTC, HERE, YT_ID, iso, ms,
                        BASE, DELTA, rows, youtube, public, request, Denied)
from monitor_sources25 import sources

LIB = Path('biblioteca29.json')
STATE = Path('estadoBiblioteca29.json')
AUDIT = Path('auditoria29.json')
LIST_ID = re.compile(r'[A-Za-z0-9_-]{10,100}')
MAX_DAY = 1650  # unidades reservadas para esta tarea, no la cuota del proyecto
MAX_FIRST, MAX_SECOND, MAX_NEXT = 720, 350, 215
MAX_AGE = 28 * 86400
SLOT = 4 * 3600
REGION = ZoneInfo('America/Los_Angeles')

class Pause(Exception):
    """Punto de control seguro para reanudar en la próxima ejecución."""

def clean(x, limit=140):
    x = re.sub(r'(?i)https?://\S+|\S+@\S+|<[^>]{0,800}>|\+?\d[\d\s().-]{7,}\d', ' ', public(x, 5000))
    return ' '.join(x.split())[:limit].strip()

def clock():
    return dt.datetime.now(UTC)

def next_target(moment):
    # El cron del archivo YAML se evalúa en UTC, al minuto 17 de cada cuarta hora.
    start = moment.astimezone(UTC)
    slot = start.replace(hour=start.hour // 4 * 4, minute=17, second=0, microsecond=0)
    return slot if slot > start else slot + dt.timedelta(seconds=SLOT)

def page_token(value):
    # Cursor de lectura de una lista pública. Nunca se guarda una URL ni una credencial.
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_~+/=.-]{0,1500}', value):
        raise Denied('Cursor no válido')
    return value

def classify(v, row, shorts):
    if row.get('startedAt'):
        return 'recorded', 'broadcast'
    i, s, sec = v['id'], v['snippet'], row['duration']
    if i in shorts:
        return 'short', 'seed'
    if not 0 < sec <= 180:
        return 'video', ''
    text = row['title']+' '+s.get('description', '')
    tags = {str(t).strip().casefold().lstrip('#') for t in s.get('tags', [])}
    if re.search(r'(?i)#shorts?\b', text) or tags.intersection({'shorts','youtubeshorts','short'}):
        return 'short', 'tag'
    # Clips editoriales. No se equipara la duración al formato Shorts/Reels.
    if re.search(r'(?i)\b(?:reels?|clips?|teaser|spot|avance|resumen|extracto|fragmento|promo|invit[aá]\w*|cortos?|breve|tr[aá]iler|anuncio|reflexi[oó]n|testimonio|c[aá]psula|minuto|vers[ií]culo)\b', text):
        return 'clip', 'editorial'
    if sec <= 60 and re.search(r'(?i)\b(?:convenci[oó]n|campa[ñn]a|evangeliza\w+|lema|misiones|congreso|oraci[oó]n|j[oó]venes|retiro|predicaci[oó]n|actividad|confraternidad|noticias?)\b', text):
        return 'clip', 'topic'
    return 'video', ''

def video(v, channels, shorts):
    s, st, d = v['snippet'], v['status'], v['contentDetails']
    if s['channelId'] not in channels:
        return None, 'outside'
    if st.get('privacyStatus') != 'public':
        return None, 'notPublic'
    if st.get('uploadStatus') != 'processed':
        return None, 'unprocessed'
    x = youtube(v, channels, shorts)
    if x is None:
        return None, 'notArchived'
    area = d.get('regionRestriction', {})
    reason = ('blockedInGQ' if 'GQ' in area.get('blocked',[]) or 'GQ' not in area.get('allowed',['GQ']) else
              'ageRestricted' if d.get('contentRating',{}).get('ytRating') else
              'embedDisabled' if st.get('embeddable') is not True else 'embedAllowed')
    typ, evidence = classify(v, x, shorts)
    item = {k:x[k] for k in ('id','platform','sourceId','source','title','date','country','region','image','url','duration','category','embeddable')}
    item.update(type=typ, description=clean(s.get('description')),availability=reason)
    if evidence:
        item['evidence']=evidence
    if x.get('startedAt'):
        item.update(startedAt=x['startedAt'],endedAt=x['endedAt'])
    if typ=='short' and evidence=='seed':
        item['url']='https://www.youtube.com/shorts/'+v['id']
    else:
        item['url']='https://www.youtube.com/watch?v='+v['id']
    return item, reason

def list_data(v, src):
    s = v['snippet']
    if s['channelId'] != src['accountId'] or not LIST_ID.fullmatch(v['id']):
        raise Denied('Lista ajena')
    if v['status']['privacyStatus'] != 'public' or reject([v['id'],s['title'],s.get('description','')]):
        return
    imgs = s.get('thumbnails',{})
    image = next((imgs[k]['url'] for k in ('medium','high','default') if k in imgs), '')
    if not re.fullmatch(r'https://(?:i\d?\.ytimg\.com|img\.youtube\.com)/[\w/.-]+',image):
        image=''
    return dict(id=v['id'],sourceId=src['id'],source=src['source'],title=public(s['title'],200),
                description=clean(s.get('description'),340),image=image,date=s['publishedAt'],
                url='https://www.youtube.com/playlist?list='+v['id'],count=int(v['contentDetails']['itemCount']))

def run(config):
    key = config.get('youtube')
    if not isinstance(key,str) or not key:
        raise Denied('Sin autorización')
    configure(config.get('bloqueos') or [])
    ch = {s['accountId']:s for s in sources().values() if s['platform']=='youtube' and s.get('enabled',True) and not reject(s)}
    if not ch:
        raise Denied('Sin canales autorizados')
    allowed = {v['id'] for v in ch.values()}
    seeds = set(read(HERE/'ids27.json')['shorts'])
    started = clock()
    begin = time.monotonic()
    epoch = int(started.timestamp())
    stamp = iso(started)
    day = started.astimezone(REGION).date().isoformat()
    state = read(STATE) if STATE.exists() else {}
    old = read(LIB) if LIB.exists() else {}
    checked = state.get('checked',{})
    previous = state.get('finishedAt')
    before = int(state.get('spent',0)) if state.get('day')==day else 0
    prior_run = int(state.get('round',1 if old else 0))
    cap = min(MAX_FIRST if not old else MAX_SECOND if prior_run==1 else MAX_NEXT, MAX_DAY-before)
    if cap<=0:
        print('::warning::Presupuesto diario de la biblioteca alcanzado. Se conserva el índice.')
        return
    usage = Counter()
    errors = Counter()

    def api(method, **params):
        if sum(usage.values()) >= cap or time.monotonic()-begin >= 420:
            raise Pause
        usage[method]+=1
        try:
            data=request(YOUTUBE+method+'?'+urlencode({k:v for k,v in params.items() if v!=''}), {'X-Goog-Api-Key':key})
        except Denied as exc:
            code = str(exc) if re.fullmatch(r'HTTP [0-9]{3}',str(exc)) else 'transport'
            errors[method+' '+code]+=1
            if errors[method+' '+code]==1:
                print('Incidencia del proveedor', method, code, flush=True)
            raise
        if sum(usage.values()) % 50 == 0:
            print('Consultas de metadatos', sum(usage.values()), flush=True)
        if not isinstance(data,dict) or not isinstance(data.get('items',[]),list) or data.get('error'):
            raise Denied('Respuesta no válida')
        data.setdefault('items',[])
        page_token(data.get('nextPageToken',''))
        return data
    historic = read(BASE)
    changes = read(DELTA) if DELTA.exists() else {}
    if changes and changes.get('baseAt') != historic['updatedAt']:
        raise Denied('Base desfasada')
    baseline = {**rows(historic),**rows(changes)}
    for ident in changes.get('removed',[]):
        baseline.pop(ident,None)
    target = [uid[3:] for uid in baseline if uid.startswith('yt_') and YT_ID.fullmatch(uid[3:])]
    items = {x['id'][3:]:x for x in old.get('items',[]) if x['sourceId'] in allowed and not reject([x['id'],x['title'],x['description']]) and epoch-checked.get(x['id'][3:],0)<MAX_AGE}
    initial=set(items)
    pl = {p['id']:p for p in old.get('playlists',[]) if p['sourceId'] in allowed and not reject([p['id'],p['title'],p['description']])}
    statuses=state.get('classification',{})
    refs=state.get('lists',{})
    channels=state.get('channels',{})
    active, seen = {}, set()
    missed = Counter()
    returned = set()
    def validate(ids):
        if not ids:
            return
        found=api('videos',id=','.join(ids),part='snippet,status,contentDetails,liveStreamingDetails',
                  fields='items(id,snippet(channelId,channelTitle,title,description,tags,publishedAt,liveBroadcastContent,thumbnails),status(privacyStatus,uploadStatus,embeddable),contentDetails(duration,regionRestriction,contentRating),liveStreamingDetails(actualStartTime,actualEndTime,scheduledStartTime))')
        videos={v['id']:v for v in found['items']}
        if set(videos)-set(ids):
            raise Denied('Identificador no solicitado')
        for i in ids:
            try:
                x, r = video(videos[i],ch,seeds) if i in videos else (None,'unavailable')
            except ERRORS:
                errors['invalidItem']+=1
                continue
            checked[i]=epoch
            returned.add(i)
            if x:
                items[i]=x
            else:
                missed[r]+=1
                items.pop(i,None)
            if 'yt_'+i in baseline:
                statuses[i]=r
    def source_error(rec, reason):
        errors[reason]+=1
        rec['failures']=rec.get('failures',0)+1
        rec['retryAt']=epoch+min(86400,300*2**min(8,rec['failures']))
    def good(rec):
        rec.update(failures=0,retryAt=0,lastSuccess=stamp)
    def channels_and_lists():
        data=api('channels',id=','.join(ch),part='snippet,contentDetails',maxResults=50,
                 fields='items(id,snippet(title,customUrl),contentDetails/relatedPlaylists/uploads)')
        for v in data['items']:
            cid=v['id']
            if cid not in ch:
                raise Denied('Canal no autorizado')
            src=ch[cid];sid=src['id']
            upl=v['contentDetails']['relatedPlaylists']['uploads']
            if not LIST_ID.fullmatch(upl):
                raise Denied('Lista de subidas no válida')
            active[sid]=upl
            rec=channels.setdefault(sid,{})
            rec.update(channelId=cid, title=public(v['snippet']['title'],120),
                       handle=public(v['snippet'].get('customUrl'),100),source=src['source'])
        for src in ch.values():
            sid=src['id']
            rec=channels.setdefault(sid,{})
            if sid not in active:
                source_error(rec,'channel')
                continue
            if rec.get('retryAt',0)>epoch:
                continue
            try:
                tok = rec.get('cursor','')
                known = set(rec.get('pages',[])) if tok else set()
                while True:
                    res = api('playlists',channelId=src['accountId'],part='snippet,status,contentDetails',
                              maxResults=50,pageToken=tok,fields='nextPageToken,items(id,snippet(channelId,title,description,publishedAt,thumbnails),status/privacyStatus,contentDetails/itemCount)')
                    for v in res['items']:
                        p=list_data(v,src)
                        if not p:
                            continue
                        pid=p['id'];known.add(pid)
                        oldp=pl.get(pid,{})
                        if p['count']!=oldp.get('count'):
                            refs.pop(pid,None)
                            oldp={}
                        pl[pid]={**oldp,**p}
                    nxt=res.get('nextPageToken','')
                    if nxt and nxt==tok:
                        raise Denied('Paginación repetida')
                    tok=nxt
                    rec.update(cursor=tok,pages=sorted(known) if tok else [])
                    if not tok:
                        break
                for pid,p in list(pl.items()):
                    if p['sourceId']==sid and pid not in known:
                        pl.pop(pid)
                        refs.pop(pid,None)
                rec.update(lastListScan=epoch,playlistCount=len(known))
                good(rec)
            except ERRORS:
                rec.update(cursor='',pages=[])
                source_error(rec,'playlistIndex')
    def page(pid, is_upload):
        rec = refs.setdefault(pid,{})
        tok=rec.get('cursor','')
        data=api('playlistItems',playlistId=pid, maxResults=50, pageToken=tok,part='contentDetails,snippet,status',
                 fields='nextPageToken,items(snippet(position,videoOwnerChannelId),contentDetails/videoId,status/privacyStatus)')
        entries=sorted(data['items'],key=lambda x:x['snippet']['position'])
        ids=[]
        for v in entries:
            i=v.get('contentDetails',{}).get('videoId','')
            owner=v['snippet'].get('videoOwnerChannelId')
            if (v.get('status',{}).get('privacyStatus','public')!='public' or not YT_ID.fullmatch(i)
                    or owner and owner not in ch):
                missed['unknownOrExternal']+=1
                continue
            ids.append(i)
        nxt=data.get('nextPageToken','')
        if nxt and nxt==tok:
            raise Denied('Paginación repetida')
        pending=[i for i in dict.fromkeys(ids) if epoch-checked.get(i,0)>7*86400]
        validate(pending)
        seen.update(ids)
        if not is_upload:
            # Conservar una lista ya publicada durante un repaso de varias rondas.
            oldids=rec.get('workingIds',pl[pid].get('ids',[])) if tok else []
            oldids.extend('yt_'+i for i in ids if i in items)
            if nxt and pl[pid].get('complete'):
                rec['workingIds']=oldids
            else:
                rec.pop('workingIds',None)
                pl[pid].update(ids=oldids, complete=not bool(nxt),checkedAt=stamp)
        elif not tok and ids:
            rec.update(latestId='yt_'+ids[0],latestDate=items.get(ids[0],{}).get('date',''))
        good(rec)
        rec.update(cursor=nxt, page=(rec.get('page',0)+1 if tok else 1),complete=not bool(nxt),lastPage=epoch)
        if not nxt:
            rec['lastComplete']=epoch
        return bool(nxt)
    try:
        channels_and_lists()
        pending=[i for i in target if epoch-checked.get(i,0)>=7*86400 or i not in statuses]
        pending.sort(key=lambda i:checked.get(i,0))
        for ix in range(0,min(len(pending),3100 if not old else 700),50):
            validate(pending[ix:ix+50])
        tasks=[]
        # Una página por turno evita que un canal grande monopolice la cuota.
        for pid in list(pl)+list(active.values()):
            upload=pid in active.values()
            rec=refs.get(pid,{})
            if rec.get('retryAt',0)>epoch or (rec.get('complete') and epoch-rec['lastComplete']<(7*86400 if upload else 86400)):
                continue
            sid=pl[pid]['sourceId'] if not upload else next(s for s,v in active.items() if v==pid)
            rank=0 if sid in ('yt-ge','yt-malabo') else 1 if not upload and re.search('ardao|ardila|predica|enseña|programa|mensaje',pl[pid]['title'],re.I) else 2
            tasks.append((rec.get('lastPage',0),rank,pid,upload))
        queue=deque((p,up) for _,_,p,up in sorted(tasks))
        while queue:
            pid,upload=queue.popleft()
            try:
                if page(pid,upload):
                    queue.append((pid,upload))
            except ERRORS as e:
                rec=refs[pid]
                if str(e)=='HTTP 400':
                    rec['cursor']=''
                source_error(rec,'playlistPage')
                if str(e) in ('HTTP 403','HTTP 429'):
                    raise Pause
    except Pause:
        pass
    if not active or not items:
        raise Denied('Sin datos confirmados')
    for p in pl.values():
        p['ids']=[u for u in p.get('ids',[]) if u[3:] in items]
        p['complete']=bool(p.get('complete'))
    for pid in list(refs):
        if pid not in pl and pid not in active.values():
            del refs[pid]
    reports=[]
    for sid,upl in active.items():
        c=channels[sid]
        rec=refs.get(upl,{})
        reports.append(dict(id=sid,**{k:c.get(k,'') for k in ['title','handle','channelId','source','lastSuccess','failures']},
                            latestId=rec.get('latestId',''),latestDate=rec.get('latestDate',''),
                            uploadsComplete=rec.get('complete',False),page=rec.get('page',0),pending=not bool(rec.get('complete')),
                            status='error' if c.get('failures') or rec.get('failures') else 'ok'))
    finished=clock()
    end=iso(finished)
    types=Counter(x['type'] for x in items.values())
    expected=next_target(dt.datetime.fromtimestamp(ms(previous)//1000,UTC)) if previous else None
    late=max(0,int((started-expected).total_seconds())) if expected else None
    if late and late>300:
        print('::warning::La biblioteca se ha comprobado',late,'segundos después de la primera hora prevista.')
    if errors:
        print('::warning::Se han registrado incidencias pendientes de revisión en las fuentes.')
    info=dict(checkedAt=end,startedAt=stamp,finishedAt=end,seconds=round(time.monotonic()-begin,2),
              event=os.getenv('GITHUB_EVENT_NAME','local'),intervalSeconds=SLOT,previous=previous,
              expected=iso(expected) if expected else None, delaySeconds=late,
              nextTarget=iso(next_target(finished)),requests=sum(usage.values()),requestsByMethod=usage,
              quotaBudget=MAX_DAY,spent=before+sum(usage.values()),quotaDay=day,errors=errors,
              checked=len(returned),discovered=len(seen),incorporated=len(set(items)-initial),
              duplicatesAvoided=max(0,sum(len(l['ids']) for l in pl.values())-len(set(i for l in pl.values() for i in l['ids']))),
              omitted=missed,playlists=len(pl),complete=sum(p['complete'] for p in pl.values()),
              total=len(items),types=types,eligible=sum(bool(x['embeddable']) for x in items.values()),
              baseline=len(target),baselineChecked=sum(i in statuses for i in target))
    out=dict(updatedAt=end,playlists=sorted(pl.values(),key=lambda v:v['date'],reverse=True),
             items=sorted(items.values(),key=lambda v:v['date'],reverse=True),stats=info,sources=reports)
    working=dict(day=day,spent=info['spent'],finishedAt=end,round=prior_run+1,channels={k:v for k,v in channels.items() if k in allowed},
                 lists=refs,checked={i:x for i,x in checked.items() if (i in items or 'yt_'+i in baseline) and epoch-x<MAX_AGE},
                 classification={i:r for i,r in statuses.items() if 'yt_'+i in baseline})
    audit=dict(stats=info,sources=reports,results=[dict(id='yt_'+i,status=statuses.get(i,'pending'),
               checkedAt=checked.get(i),type=items.get(i,{}).get('type',''),sourceId=items.get(i,{}).get('sourceId','')) for i in target])
    blobs={LIB:encoded(out),STATE:encoded(working),AUDIT:encoded(audit)}
    if any(len(raw)>48_000_000 or key.encode() in raw for raw in blobs.values()):
        raise Denied('Contenido no publicable')
    for path,raw in blobs.items():
        tmp=path.with_suffix('.tmp')
        tmp.write_bytes(raw)
        tmp.replace(path)
    print(encoded(info).decode())
    return out

if __name__=='__main__':
    try:
        run(json.loads(os.environ.pop('MMM_DIRECTOS_CONFIG','{}')))
    except ERRORS as exc:
        print('Comprobación detenida', type(exc).__name__,flush=True)
        raise SystemExit('No se ha podido verificar el catálogo. Se mantiene la edición previa.') from None
