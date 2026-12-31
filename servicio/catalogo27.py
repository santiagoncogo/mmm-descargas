"""Índice de grabaciones públicas del directorio. No envía avisos ni modifica Firestore."""
import json,os,re,urllib.parse,html,datetime as dt
from pathlib import Path
from monitor_store25 import request,Denied
from feed import configure,reject
HERE=Path(__file__).parent
ISO=dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
def read(p):return json.loads(Path(p).read_bytes())
def write(p,x,limit):
    data=json.dumps(x,ensure_ascii=False,separators=(',',':')).encode()
    if len(data)>limit:raise ValueError('Se requiere compactación')
    Path(p).write_bytes(data)
def ms(s):return int(dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()*1000) if s else 0
def duration(s):
    m=re.fullmatch(r'P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?',s or '')
    return sum(int(v or 0)*k for v,k in zip(m.groups(),[86400,3600,60,1])) if m else 0
config=json.loads(os.environ.pop('MMM_DIRECTOS_CONFIG'))
configure(config.get('bloqueos') or [])
key=config['youtube']
sources={s['accountId']:s for s in read(HERE/'monitor25.json') if s['platform']=='youtube'}
seeds=read(HERE/'ids27.json')
cost=0
def api(endpoint,**kwargs):
    global cost
    cost+=1
    if cost>270:raise Denied('Límite por ejecución')
    return request('https://www.googleapis.com/youtube/v3/'+endpoint+'?'+urllib.parse.urlencode(kwargs),{'X-Goog-Api-Key':key})
base=Path('historial27.json')
delta=Path('novedades27.json')
initial=not base.exists() or os.getenv('REINDEX')=='true'
snapshot=read(base) if not initial else {}
prior=read(delta) if delta.exists() and not initial else {}
def index(d):return {x['id']:x for k in ['history','items'] for x in d.get(k,[])}
old=index(snapshot);current={k:dict(v) for k,v in {**old,**index(prior)}.items()}
for i in prior.get('removed',[]):current.pop(i,None)
known=set(current)
selected=dict.fromkeys(seeds['ids'] if initial else [])
channels={}
if initial:
    info=api('channels',part='contentDetails',id=','.join(sources),maxResults=50)
    uploads={c['id']:c['contentDetails']['relatedPlaylists']['uploads'] for c in info['items']}
else:uploads={c:'UU'+c[2:] for c in sources}
for c,src in sources.items():
    token='';n=0
    for p in range((37 if src['region']=='GQ' else 100) if initial else 1):
        page=api('playlistItems',part='contentDetails',playlistId=uploads[c],maxResults=50 if initial else 10,pageToken=token)
        ids=[x['contentDetails']['videoId'] for x in page['items']]
        selected.update(dict.fromkeys(ids));n+=len(ids);token=page.get('nextPageToken')
        if not token:break
    channels[c]=dict(n=n,more=bool(token),total=page['pageInfo']['totalResults'])
if not initial and known:
    ks=sorted(known);start=(ms(ISO)//300000*10)%len(ks)
    selected.update(dict.fromkeys(i[3:] for i in (ks+ks)[start:start+10]))
audit={};excluded=0
ids=list(selected)
for j in range(0,len(ids),50):
    part=ids[j:j+50]
    data=api('videos',part='snippet,status,contentDetails,liveStreamingDetails',id=','.join(part),maxResults=50)
    got={v['id']:v for v in data['items']}
    for i in part:
        uid='yt_'+i
        if i not in got:
            audit[i]={'missing':True}
            current.pop(uid,None);continue
        v=got[i];s=v['snippet'];c=s['channelId'];st=v['status'];cd=v['contentDetails'];live=v.get('liveStreamingDetails',{})
        title=html.unescape(s['title']);desc=html.unescape(s.get('description',''))
        if reject([i,title,desc,s.get('channelTitle','')]):
            excluded+=1;current.pop(uid,None);continue
        sec=duration(cd.get('duration'));t0=ms(live.get('actualStartTime'));t1=ms(live.get('actualEndTime'))
        public=st.get('privacyStatus')=='public' and st.get('uploadStatus')=='processed'
        area=cd.get('regionRestriction',{});age=cd.get('contentRating',{}).get('ytRating','')
        emb=st.get('embeddable') is True
        thumb=next((s['thumbnails'][k]['url'] for k in ['high','medium','default'] if k in s.get('thumbnails',{})),'')
        short=i in seeds['shorts'] or bool(re.search(r'#shorts?\b',title+' '+desc,re.I) and 0<sec<=180)
        if st.get('privacyStatus')!='public':
            current.pop(uid,None);continue
        audit[i]=dict(title=title,channel=c,author=s['channelTitle'],date=s['publishedAt'],privacy=st.get('privacyStatus'),status=st.get('uploadStatus'),embedded=emb,region=area,age=age,duration=sec,start=t0,end=t1,short=short,photo=bool(thumb))
        if c not in sources or not public or not thumb or (live and not (0<t0<t1)) or s.get('liveBroadcastContent') in ('live','upcoming'):
            current.pop(uid,None);continue
        src=sources[c];category=next((name for name,pat in [('Convenciones','convenci[oó]n'),('Cultos','culto'),('Campañas','campaña'),('Entrevistas','entrevista'),('Predicaciones','predicaci[oó]n'),('Conferencias','conferencia'),('Misiones','misioner')] if re.search(pat,title,re.I)),'Transmisiones' if t0 else 'Vídeos')
        item=dict(id=uid,platform='youtube',title=title,description=desc.strip()[:340],source=src['source'],url='https://www.youtube.com/'+('shorts/' if short and not t0 else 'watch?v=')+i,image=thumb,region=src['region'],country=src['country'],church='Central de Malabo' if src['id']=='yt-malabo' else '',pastor='',missionary='Digna Eribe' if i=='vKI30xkMkrU' else '',category=category,duration=sec,date=s['publishedAt'])
        if t0: item.update(startedAt=t0,endedAt=t1,status='recorded' if emb and not age and 'GQ' not in area.get('blocked',[]) and 'GQ' in area.get('allowed',['GQ']) else 'unavailable')
        else:item['type']='short' if short else 'video'
        if initial and src['id']=='yt-bethel' and not t0 and not short and ms(ISO)-ms(s['publishedAt'])>366*86400000: continue
        current[uid]=item
# Conservar la atribución de cada canal. El título puede precisar el territorio
# de una convención internacional, sin inferir sedes, fechas ni parentescos.
for row in current.values():
    title=row['title']
    if re.search(r'convenci[oó]n(?: nacional)?(?: en)? #?[áa]frica\b',title,re.I):
        row['category']='Convenciones'
        if re.search('Guinea Ecuatorial',title,re.I):
            row['region']='GQ';row['country']='GQ'
        elif row['region']=='INT':
            row['region']='AF'
        who=re.search(r'\|\s*(Rev\. [A-Za-zñÑÁÉÍÓÚáéíóú ]{6,60})$',title)
        if who:row['pastor']=who[1].strip()
def split(rows):
    return dict(history=sorted((x for x in rows if x.get('startedAt')),key=lambda x:-x['startedAt']),items=sorted((x for x in rows if not x.get('startedAt')),key=lambda x:x['date'],reverse=True))
if initial or len(set(current)-set(old))>600:
    if not current:raise Denied('Catálogo vacío')
    write(base,dict(updatedAt=ISO,**split(current.values())),11_990_000)
    write(delta,dict(baseAt=ISO,updatedAt=ISO,history=[],items=[],removed=[]),2_000_000)
else:
    obj=dict(baseAt=snapshot['updatedAt'],removed=sorted(set(old)-set(current)),**split([x for k,x in current.items() if x!=old.get(k)]))
    if obj!={k:v for k,v in prior.items() if k!='updatedAt'}:
        write(delta,dict(updatedAt=ISO,**obj),2_000_000)
if initial:
    write('revision27.json',dict(checkedAt=ISO,channels=channels,videos=audit,queries=cost,excluded=excluded),8_000_000)
print('Consultas',cost,'Referencias',len(ids),'Registros',len(current),'Historial',len(split(current.values())['history']),'Exclusiones',excluded)
