"""Normalización editorial de las fuentes públicas del monitor."""
import hashlib
import html
import re
import unicodedata
import urllib.parse as parse

# Se conservan las exclusiones del catálogo institucional al no haber reglas adicionales.
BASE_TERMS=frozenset({
    "9c7efb55668d2ff9c3dba8f5017bd164de78bc58c428db9b366400338074caa3",
    "e0d738f2b7937658462358697c3a82b6508439251b0b9bca6af9503ca802eb55",
    "feef6398f1c78659c84239256bc824a4c63ad8c99f635edac186e797fa805af2",
    "6d11e0819d83808eea1e557278411cf8cd306d8f6de8d712388b3c2e021c3313",
})
BASE_ITEM="ee5ce7e26c08536b1f8b4e650668b314f9b77114abd3af4f256215435817d1bd"
patterns=()

def configure(blocked):
    global patterns
    if not isinstance(blocked,list) or len(blocked)>80 or not all(
            isinstance(v,str) and 0<len(v)<=500 for v in blocked):
        raise ValueError("Lista de exclusiones inválida")
    patterns=tuple(re.compile(item,re.I) for item in blocked)

def digest(item):
    return hashlib.sha256(item.encode()).hexdigest()

def reject(value):
    text=unicodedata.normalize("NFKD",parse.unquote(html.unescape(str(value)))).lower()
    text=re.sub("[\u0300-\u036f\u200b-\u200d]","",text)
    if any(p.search(text) for p in patterns):
        return True
    for token in re.findall(r"[0-9a-z_-]{11,}",text):
        if any(digest(token[i:i+11])==BASE_ITEM for i in range(len(token)-10)):
            return True
    words=list(re.finditer(r"[a-z]+",text))
    for i,word in enumerate(words):
        candidate=word.group()
        end=word.end()
        for part in words[i+1:i+3]:
            if len(candidate)>=10:break
            if not re.fullmatch(r"[\W_]*",text[end:part.start()]):break
            candidate+=part.group()
            end=part.end()
        if 10<=len(candidate)<=12 and digest(candidate) in BASE_TERMS:
            return True
    return False

def clean(value,limit=300):
    s=html.unescape(str(value or ""))
    s=re.sub(r"<[^>]{1,1500}>"," ",s)
    return re.sub(r"\s+"," ",s).strip()[:limit]
