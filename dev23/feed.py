"""Registro público e importador de metadatos para MMM Guinea Ecuatorial.

python3 dev23/feed.py --audit --history      # revisión y primera importación
python3 dev23/feed.py --only Facebook --audit --out resultados.json
python3 dev23/feed.py --public-registry qa23/sync/registro23.json

No se abre una sesión, no se reenvían cookies y nunca se solicitan archivos
audiovisuales. Las redes sin un canal público autorizado se comprueban como
referencias y no se tratan como fuentes sincronizadas.
"""
import argparse
import concurrent.futures as futures
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import ssl
import time
import unicodedata
import urllib.error
import urllib.parse as parse
import urllib.request as http
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parent
NOW = datetime.now(timezone.utc).replace(microsecond=0)
STAMP = NOW.isoformat().replace('+00:00','Z')
INTERVAL = 120
NEXT = (NOW.replace(minute=17,second=0) + timedelta(
    hours=(0 if NOW.minute < 17 else 1) + (NOW.hour+(NOW.minute>=17))%2))
DOMAINS = {'mmmoficial.org','mmm-murcia.com','impactoevangelistico.net','betheltv.tv','bethelradio.fm',
 'bethel.fm','documents1.worldbank.org','facebook.com','instagram.com','tiktok.com','whatsapp.com',
 'youtube.com','youtube-nocookie.com','archive.org','audiomack.com','1024terabox.com','terabox.com',
 'ytimg.com'}
IDENT = re.compile(r'UC[a-zA-Z0-9_-]{22}')
VID = re.compile(r'[\w-]{11}',re.ASCII)
DENY = re.compile(r'(?<![a-z])jos[eé][\W_]*e?[\W_]*'+bytes([109,105,115,115,63,105,109,105]).decode()+r'(?![a-z])',re.I)
BLOCK_VIDEO = bytes([82,85,72,101,115,76,72,111,82,104,89]).decode().lower()
class Limited(Exception): pass

def reject(value):
    text=unicodedata.normalize('NFKD',parse.unquote(html.unescape(str(value)))).lower()
    text=re.sub('[\u0300-\u036f\u200b-\u200d]','',text)
    return BLOCK_VIDEO in text or bool(DENY.search(text))

def clean(value, limit=300):
    s=html.unescape(str(value or ''))
    s=re.sub(r'<[^>]{1,1500}>',' ',s)
    return re.sub(r'\s+',' ',s).strip()[:limit]

def when(value):
    if not value:return ''
    try:d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    except ValueError:
        try:d=parsedate_to_datetime(str(value))
        except (TypeError,ValueError,OverflowError):return ''
    if not d.tzinfo:d=d.replace(tzinfo=timezone.utc)
    if d>NOW or d.year<1900:return ''
    return d.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00','Z')

def host(url):
    if not isinstance(url,str) or any(c in url for c in ('\\','\n','\r','\t')):return ''
    try:
        u=parse.urlsplit(url)
        if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or not u.hostname:return ''
    except ValueError:return ''
    return next((h for h in DOMAINS if u.hostname==h or u.hostname.endswith('.'+h)),'')

def safe(url):
    if not url or not host(url) or reject(url) or len(url)>1600:return ''
    u=parse.urlsplit(url)
    if re.search(r'/(?:login|checkpoint|consent|accounts|oauth|signup|recover|auth|challenge|privacy/consent)(?:[./?]|$)',u.path,re.I):return ''
    params=[(k,v) for k,v in parse.parse_qsl(u.query) if k in ('id','story_fbid','v','p','channel_id','list','fbid','paged') and re.fullmatch(r'[A-Za-z0-9_-]{1,120}',v)]
    return parse.urlunsplit((u.scheme,u.hostname,u.path or '/',parse.urlencode(sorted(params)),''))

def restricted(u):
    return not safe(u) or re.search(r'/(?:share|groups?|s|join|invite)(?:/|$)',parse.urlsplit(u).path,re.I)

def public(reg):
    rows=[]
    for src in reg:
        if src.get('privateCheck') or restricted(src['url']):continue
        item={k:v for k,v in src.items() if k not in ('aliases','privateCheck')}
        item['url']=safe(item['url']);rows.append(item)
    return rows

# No redirecciones fuera de la plataforma, cookies, claves o destinos internos.
class Redirect(http.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not safe(newurl) or host(req.full_url)!=host(newurl):raise Limited('El proveedor requiere autorización o redirige fuera del dominio.')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def fetch(url,checks,*,short=False):
    if not safe(url) or reject(url):raise Limited('El dominio no está autorizado.')
    check={'url':safe(url),'checkedAt':STAMP};checks.append(check)
    try:
        req=http.Request(url,headers={'User-Agent':'MMMGuineaEcuatorial/1.0 (+https://mmm-guinea-ecuatorial.web.app/)',
            'Accept':'application/rss+xml,application/atom+xml,text/html,application/json,application/xml,*/*;q=0.5'})
        with http.build_opener(Redirect()).open(req,timeout=12) as res:
            target=safe(res.url)
            if not target:raise Limited('La página requiere autorización.')
            check.update(http=res.status,urlFinal=target)
            if res.status!=200:raise Limited('Respuesta HTTP '+str(res.status))
            content=res.headers.get_content_type()
            check['format']=content
            if content=='application/pdf':return b''
            raw=res.read(64000 if short else 3_750_001)
            if len(raw)>3_750_000:raise Limited('La respuesta supera el límite de lectura.')
            head=raw[:50000].lower()
            if b'cf-chl-' in head or b'captcha challenge' in head or b'<title>just a moment' in head or b'id="login_form"' in head or b'login to facebook' in head:
                raise Limited('Se necesita acceso autorizado por la plataforma.')
            return raw
    except urllib.error.HTTPError as e:
        check['http']=e.code;check['error']='HTTP '+str(e.code)
    except (urllib.error.URLError,TimeoutError,OSError,ssl.SSLError,ValueError) as e:
        check['error']='Conexión no disponible ('+type(e).__name__+').'
    except Limited as e:check['error']=str(e)
    raise Limited(check['error'])

class Page(HTMLParser):
    def __init__(self,data):
        super().__init__();self.meta={};self.links=[];self.feeds=[];self.heading=[];self.inside=False
        self.feed(data.decode('utf-8','replace'))
    def handle_starttag(self,tag,attrs):
        e=dict(attrs);href=e.get('href') or ''
        if tag=='meta':
            key=e.get('property') or e.get('name') or e.get('itemprop')
            if key:self.meta[key]=(e.get('content') or '').strip()
        if tag=='link' and e.get('type') in ('application/rss+xml','application/atom+xml'):self.feeds.append(href)
        if tag=='a' and href:self.links.append(href)
        if tag=='h1':self.inside=True
        if tag=='time' and e.get('datetime'):self.meta.setdefault('datePublished',e['datetime'])
    def handle_endtag(self,tag):
        if tag=='h1':self.inside=False
    def handle_data(self,data):
        if self.inside:self.heading.append(data)

def image(src,raw):
    value=safe(raw)
    return value if value and not restricted(value) and (host(value)==host(src['url']) or host(value)=='ytimg.com') else ''

def post(src,url,title,date='',pic='',video='',author='',categories=(),description=''):
    url=safe(url);title=clean(title,500)
    if not url or host(url)!=host(src['url']) or not title or reject((url,title,pic,author,categories,description)):return
    if url.rstrip('/')==src['url'].rstrip('/') and not src.get('article'):return
    if restricted(url):return
    if video and (src['mode']!='youtube' or not VID.fullmatch(video)):return
    if video:url='https://www.youtube.com/watch?v='+video
    uid='yt-'+video if video else 'art-'+hashlib.sha256(url.rstrip('/').encode()).hexdigest()[:24]
    byline=clean(author,90) if author else src['name']
    if '@' in byline or re.search(r'\d{7}',byline):byline=src['name']
    thumb=image(src,pic)
    return {'id':uid,'sourceId':src['id'],'platform':src['platform'],'originalId':video or url,
            'url':url,'title':title,'description':clean(description,460),'author':byline,'byline':byline,
            'thumbnail':thumb,'image':thumb,'date':when(date),'type':'video' if video else 'article',
            'video':url if video else '', 'scope':src['scope'],'country':src['country'],'priority':src['priority'],
            'categories':list(dict.fromkeys([clean(c,60) for c in categories if c]))[:14] or ([src['categories'][0]] if src['categories'] else []),
            'relatedSources':[src['id']]}

def parse_feed(data,src):
    if re.search(br'<!DOCTYPE|<!ENTITY',data,re.I):raise Limited('Documento XML no admitido.')
    root=ET.fromstring(data)
    if root.tag.split('}')[-1] not in ('rss','feed','RDF'):raise Limited('El servidor no devolvió un canal RSS o Atom.')
    rows=[]
    if src['mode']=='youtube':
        actual=root.findtext('{*}channelId','').strip()
        # El identificador de la raíz Atom puede omitir UC. Cada entrada
        # sí debe coincidir exactamente con el canal completo de la firma.
        if actual not in (src['accountId'],src['accountId'][2:]):raise Limited('El identificador del canal no coincide.')
    for node in list(root.iterfind('.//{*}item'))+list(root.iterfind('{*}entry')):
        if reject(' '.join(node.itertext())):continue
        def text(key):return (node.findtext('{*}'+key,'') or '').strip()
        video=text('videoId')
        if src['mode']=='youtube' and (not video or text('channelId')!=src['accountId']):continue
        link=text('link') or next((x.get('href') for x in node.findall('{*}link') if x.get('rel','alternate')=='alternate'),'')
        pic=next((x.get('url') for x in node.findall('.//{*}thumbnail')+node.findall('{*}enclosure') if x.get('url')),'')
        if not pic:
            embedded=re.search(r'<img\s[^>]{0,750}src=["\x27]([^"\x27]+)',text('encoded'),re.I)
            if embedded:pic=embedded[1]
        author=node.findtext('{*}author/{*}name') if video else ''
        row=post(src,link,text('title'),text('published') or text('pubDate') or text('date'),pic,video,author,[x.text for x in node.findall('{*}category') if x.text])
        if row:rows.append(row)
    return rows

def article(src,url,doc):
    meta=doc.meta
    if reject(meta):return
    canonical=meta.get('og:url') or (src.get('permanentUrl') if src.get('article') else '')
    if canonical and safe(canonical) and host(canonical)==host(url) and parse.urlsplit(canonical).path!='/' and not restricted(canonical):
        url=canonical
    return post(src,url,meta.get('og:title') or ''.join(doc.heading),meta.get('article:published_time') or meta.get('datePublished'),
                parse.urljoin(url,meta.get('og:image','')) if meta.get('og:image') else '')

def discover(src,doc,checks,history):
    base=src['url'];path=src['newsPath']
    pool={}
    def links(page):
        for ref in page.links:
            url=safe(parse.urljoin(base,ref))
            if url and host(url)==host(base) and re.fullmatch(re.escape(path)+r'[\w%-]{5,}/?',parse.urlsplit(url).path):
                pool[url]=True
    if doc:links(doc)
    for i in range(1,4 if history else 2):
        try:page=Page(fetch(parse.urljoin(base,path+('page/'+str(i)+'/' if i>1 else '')),checks))
        except Limited:break
        before=len(pool);links(page)
        if not history or len(pool)==before:break
    rows=[]
    for url in list(pool)[:24 if history else 6]:
        try:r=article(src,url,Page(fetch(url,checks)))
        except Limited:continue
        if r:rows.append(r)
    if not rows:raise Limited('Sin noticias públicas con metadatos accesibles.')
    return rows

def read_rss(src,doc,checks,history):
    site=src['url']
    linked=[parse.urljoin(site,x) for x in doc.feeds] if doc else []
    urls=[u for u in linked if host(u)==host(site) and '/comments/' not in u]+[parse.urljoin(site,'feed/')]
    for u in dict.fromkeys(urls):
        try:items=parse_feed(fetch(u,checks),src)
        except (Limited,ET.ParseError):continue
        if items and history and host(site) in ('mmmoficial.org','impactoevangelistico.net'):
            # Historial paginado de entradas públicas de WordPress.
            known={i['id'] for i in items}
            src['historyPages']=0;src['samePost']=0
            for query in ('Guinea Ecuatorial','Congo','Mozambique','África',''):
                for page in range(1,4 if query else 5):
                    url=site+'wp-json/wp/v2/posts?'+('search='+parse.quote(query)+'&' if query else '')+'per_page=50&page='+str(page)+'&_fields=link,title,date_gmt,status,_embedded,_links&_embed=wp:featuredmedia'
                    try:rows=json.loads(fetch(url,checks))
                    except (Limited,ValueError):break
                    if not isinstance(rows,list):break
                    src['historyPages']+=1
                    for entry in rows:
                        if entry.get('status')!='publish':continue
                        media=(entry.get('_embedded') or {}).get('wp:featuredmedia',[])
                        pic=''
                        if media and isinstance(media[0],dict) and media[0].get('media_type')=='image':
                            details=media[0].get('media_details') or {}
                            sizes=details.get('sizes',{}) if isinstance(details,dict) else {}
                            pic=next((sizes[k]['source_url'] for k in ('medium_large','large','medium')
                                      if k in sizes and sizes[k].get('source_url')),media[0].get('source_url',''))
                        record=post(src,entry.get('link',''),entry.get('title',{}).get('rendered',''),entry.get('date_gmt',''),pic)
                        if not record:continue
                        if record['id'] in known:src['samePost']+=1;continue
                        items.append(record);known.add(record['id'])
                    if len(rows)<50:break
        src['feedUrl']=safe(u);return items
    if src.get('newsPath'):return discover(src,doc,checks,history)
    raise Limited('No se encontró una fuente RSS disponible.')

def youtube(src,doc,checks):
    ids=[]
    for path in doc.feeds if doc else []:
        if host(path)=='youtube.com':ids+=parse.parse_qs(parse.urlsplit(path).query).get('channel_id',[])
    channel=src.get('accountId') or next((x for x in ids if IDENT.fullmatch(x)),'')
    if not IDENT.fullmatch(channel) or (ids and channel not in ids):raise Limited('El canal aún no se ha podido identificar.')
    src['accountId']=channel
    for attempt in range(2):
        # Reintentar solo fallos de servicio transitorios, nunca un rechazo de acceso.
        u='https://www.youtube.com/feeds/videos.xml?channel_id='+channel
        if attempt:time.sleep(3)
        try:rows=parse_feed(fetch(u,checks),src)
        except (Limited,ET.ParseError):
            if checks[-1].get('http') not in (500,502,503,504):break
            continue
        src['feedUrl']=u;return rows
    raise Limited('No se pudo leer el canal Atom de YouTube.')

NEEDS={
 'Facebook':'Para importar automáticamente, hace falta permiso de lectura de la página en la API de Meta. Las publicaciones de grupos requieren revisión y autorización.',
 'Instagram':'Se requiere acceso a la cuenta profesional mediante la API de Instagram de Meta.',
 'TikTok':'Se requiere la autorización del titular mediante TikTok Display API y permiso video.list.',
 'WhatsApp':'Solo se usa el enlace al canal. No se consultan grupos ni conversaciones.',
 'TeraBox':'El propietario debe autorizar la incorporación de los archivos individuales.',
 'Audiomack':'El reproductor de la aplicación utiliza enlaces individuales autorizados.',
 'Internet Archive':'La biblioteca multimedia gestiona por separado las colecciones autorizadas.'}

def inspect(source,old,audit,history):
    src=dict(source);aliases=src.pop('aliases',[])
    src.update(status='manual',checkedAt=STAMP,lastSync=old.get('lastSync',''),lastPost=old.get('lastPost',''),
               nextSync=NEXT.isoformat().replace('+00:00','Z'),frequency=INTERVAL,checks=[],
               permissions='Metadatos públicos',restrictions='',error='')
    src.setdefault('accountId','')
    if not src.get('enabled',True):src['status']='disabled';return src,[]
    checks=src['checks'];url=src['url'];mode=src['mode'];doc=None;items=[]
    # En el ciclo programado no se recorren otra vez los enlaces sociales.
    if not audit and old and mode in ('manual','reference') and not src.get('article'):
        for k in ['status','checkedAt','permissions','restrictions','error','checks','accountId','permanentUrl','frequency','nextSync']:
            if k in old:src[k]=old[k]
        return src,[]
    for link in dict.fromkeys([url]+(aliases if audit else [])):
        if not audit and mode=='youtube' and src.get('accountId'):continue
        try:
            data=fetch(link,checks,short=mode=='manual')
            target=checks[-1].get('urlFinal','')
            if link==url and mode!='manual' and data:doc=Page(data)
            if target and not restricted(target) and (link==url or not src.get('permanentUrl')):
                src['permanentUrl']=target
                if mode=='manual' and not src.get('accountId'):
                    part=parse.urlsplit(target)
                    key=parse.parse_qs(part.query).get('id',[''])[0] or part.path.rstrip('/').split('/')[-1]
                    if re.fullmatch(r'@?[\w.-]{2,128}',key):src['accountId']=key
        except Limited:continue
    src['url']=safe(url)
    if mode in ('manual','reference') and not src.get('article'):
        src.update(frequency=0,nextSync='',permissions='Consulta del enlace público')
        src['restrictions']=NEEDS.get(src['platform'],'Referencia documental. Sin importación automática.')
        if any(c.get('http')==200 and not c.get('error') for c in checks):src['status']=mode
        else:
            src['status']='restricted' if any(c.get('http') in (401,403,429) or 'autoriza' in c.get('error','') for c in checks) else 'error'
            src['error']=checks[0].get('error','Sin respuesta') if checks else 'Sin respuesta'
        return src,[]
    try:
        if mode=='youtube':items=youtube(src,doc,checks)
        elif mode=='rss':items=read_rss(src,doc,checks,history)
        elif src.get('article') and doc:
            item=article(src,url,doc)
            if not item:raise Limited('El artículo no ofrece una ficha pública utilizable.')
            items=[item]
        else:raise Limited('No se pudo abrir la referencia.')
        src.update(lastSync=STAMP,status='synced' if items else 'empty')
        if mode=='youtube':src['restrictions']='Catálogo público reciente publicado por YouTube en Atom.'
    except Limited as ex:
        src['status']='restricted' if any(c.get('http') in (401,403,429) for c in checks) else 'error'
        src['error']=str(ex)
    return src,items

def checked(src,old,audit,history):
    try:return inspect(src,old,audit,history)
    except Exception as ex:
        record={k:v for k,v in src.items() if k!='aliases'}
        record.update(status='error',checkedAt=STAMP,error='Respuesta no procesable ('+type(ex).__name__+').',checks=[],permissions='',restrictions='',frequency=INTERVAL)
        return record,[]

def read(path,default):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default

def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    out=path.with_suffix(path.suffix+'.tmp')
    out.write_text(json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    out.replace(path)

def synchronize(registry,previous,audit=False,history=False):
    registry=[s for s in registry if not reject(s)]
    keys={s['id'] for s in registry if s.get('enabled',True)}
    prior={s['id']:s for s in previous.get('sources',[]) if s.get('id') in keys}
    old_items={r['id']:r for r in previous.get('items',[]) if r.get('sourceId') in keys and not reject(r) and not restricted(r.get('url',''))}
    # Nunca se notifica al importar un historial o recuperar una fuente por primera vez.
    by_id={};sources=[]
    with futures.ThreadPoolExecutor(max_workers=6) as worker:
        tasks=[worker.submit(checked,s,prior.get(s['id'],{}),audit,history) for s in registry]
        for task in tasks:
            src,new=task.result()
            sid=src['id'];old=prior.get(sid,{})
            if not src.get('lastSync'):src['lastSync']=old.get('lastSync','')
            for row in new:
                previous_item=old_items.get(row['id'],{})
                historical=previous_item.get('historical') if previous_item else (
                    not old.get('lastSync') or not row['date'] or row['date']<=old['lastSync'] or history)
                row['historical']=bool(historical)
                row['firstSeen']=previous_item.get('firstSeen',STAMP)
                if row['id'] in by_id:
                    existing=by_id[row['id']]
                    related=sorted(set(existing['relatedSources']+[sid]))
                    if row['priority']<existing['priority']:
                        if not row['image']:row['image']=row['thumbnail']=existing['image']
                        by_id[row['id']]=row
                    elif not existing['image']:existing['image']=existing['thumbnail']=row['image']
                    by_id[row['id']]['relatedSources']=related
                else:by_id[row['id']]=row
            src['detected']=len(new);sources.append(src)
    duplicates=sum(s.get('samePost',0)+s.get('detected',0) for s in sources)-len(by_id)
    for uid,row in old_items.items():
        if uid not in by_id:
            # Ignorar alias antiguos cuando el medio ya dio la URL permanente.
            if any(s.get('article') and s['id']==row['sourceId'] and s['detected'] for s in sources):continue
            by_id[uid]=row
        else:by_id[uid]['relatedSources']=sorted((set(row.get('relatedSources',[]))&keys)|set(by_id[uid]['relatedSources']))
    for row in by_id.values():
        row['relatedSources']=sorted(set(row['relatedSources'])&keys)
    items=sorted(by_id.values(),key=lambda i:(i.get('date',''),i['id']),reverse=True)[:2400]
    for src in sources:
        records=[r for r in items if src['id'] in r['relatedSources']]
        src['imported']=len(records)
        src['lastPost']=src['lastPublished']=max((r['date'] for r in records),default='')
        src['frequencyHours']=src['frequency']/60
        src.setdefault('permanentUrl','')
        print(src['id'],src['status'],src['detected'],src['imported'],src['error'],flush=True)
    return {'version':1,'generatedAt':STAMP,'updatedAt':STAMP,'nextCheck':NEXT.isoformat().replace('+00:00','Z'),
            'sources':sources,'items':items,'duplicates':duplicates}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registry',type=Path,default=ROOT/'registro23.json')
    parser.add_argument('--out',type=Path,default=Path('fuentes23.json'))
    parser.add_argument('--public-registry',type=Path)
    parser.add_argument('--public',action='store_true')
    parser.add_argument('--audit',action='store_true')
    parser.add_argument('--history',action='store_true')
    parser.add_argument('--only',help='ID de la fuente o plataforma para una revisión independiente')
    args=parser.parse_args()
    reg=read(args.registry,[])
    if not reg or len(reg)!=len({s['id'] for s in reg}):parser.error('Registro vacío o duplicado')
    if args.public_registry:
        if args.public_registry.resolve()==args.registry.resolve():parser.error('El destino debe ser una copia')
        save(args.public_registry,public(reg));return
    if args.public:reg=public(reg)
    if args.only:
        if args.out.name=='fuentes23.json':parser.error('Usa --out revision.json para no sustituir el catálogo compartido')
        reg=[r for r in reg if args.only.lower() in (r['id'].lower(),r['platform'].lower())]
        if not reg:parser.error('Fuente desconocida')
    previous=read(args.out,{})
    result=synchronize(reg,previous,args.audit or not previous,args.history or not previous)
    if args.public:
        for src in result['sources']:
            for check in src['checks']:
                if restricted(check.get('urlFinal','')):check.pop('urlFinal',None)
                if restricted(check.get('url','')):check.pop('url',None)
        if reject(result) or any(s.get('privateCheck') or restricted(s['url']) for s in result['sources']):
            parser.error('Se ha detenido la publicación de un registro sin autorización pública.')
        if any(restricted(i['url']) or (i.get('image') and restricted(i['image'])) for i in result['items']):
            parser.error('Se ha omitido una salida con enlaces no públicos.')
        if not result['items']:parser.error('Se conserva el catálogo anterior al no haber contenido verificado.')
    save(args.out,result)
    print('Fuentes:',len(result['sources']),'Publicaciones únicas:',len(result['items']))

if __name__=='__main__':main()
