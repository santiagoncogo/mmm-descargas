"""Pruebas locales sin red, credenciales, dispositivos ni entregas reales."""
from datetime import datetime, timezone, timedelta
import io
import json
import sys
import unittest
from unittest.mock import patch, Mock
import push26 as push

NOW=datetime(2026,12,31,9,35,28,tzinfo=timezone.utc)
PID="P"*20
TARGET="press20-"+PID
KEY="Q"*20
NOTE="N"*20
PARENT="B"*20
SOURCE="S"*20
DEVICE="a"*32
SIGNAL={"name":"Nombre autorizado","slug":SOURCE,"stars":3,"at":NOW}
PROFILE={"uid":"autor","platform":"android","token":"dispositivo-de-prueba-"*3,
         "at":NOW-timedelta(seconds=10),"prefs":{"enabled":True,"ratings":True,"reactions":True,
         "replies":True,"reviews":True,"comments":True,"admin":False,"own":[],"sent":[],
         "quiet":[],"blocked":[],"targets":[]}}

class Store:
    def __init__(self):
        self.items={"prensa17/"+PID:{"estado":"published","author":"autor","title":"Título real"},
            f"valor24/{TARGET}/publicas/{KEY}":dict(SIGNAL),
            f"opiniones164/{TARGET}/comentarios/{NOTE}":{"kind":"reply","parent":PARENT,
               "tag":"R"*20,"name":"Nombre no público","slug":"","at":NOW,"text":"Contenido de prueba"},
            f"autor20/{TARGET}/notas/{NOTE}":{"uid":"remitente"},
            f"autor20/{TARGET}/notas/{PARENT}":{"uid":"responsable"}}
        self.rows={"actividad26":{KEY:dict(SIGNAL,target=TARGET,title="Texto no autorizado")}}
        self.devices_called=False
        self.users={DEVICE:PROFILE}
        self.forbidden=set()
        self.sent=set()
    def get(self,path):
        return self.items.get(path)
    def events(self,col,since):
        return self.rows.get(col,{}).items()
    def devices(self):
        self.devices_called=True
        return self.users.items()
    def authorized(self,path):
        return path not in self.forbidden
    def claim(self,receipt):
        if receipt in self.sent:
            return False
        self.sent.add(receipt)
        return True

class Activity(unittest.TestCase):
    def setUp(self):
        self.db=Store()
        self.request=patch.object(push,"request",return_value={"name":"projects/"+push.PROJECT+"/messages/1"}).start()
        self.addCleanup(patch.stopall)
    def cycle(self):
        return push.cycle(self.db,"temporal",NOW)
    def check(self,n):
        self.assertEqual(self.cycle()["sent"],n)
    def test_update_same_rating(self):
        self.check(1)
        url,headers,body=self.request.call_args.args
        self.assertEqual(url,push.ENDPOINT)
        self.assertEqual(headers["Authorization"],"Bearer temporal")
        message=json.loads(body)["message"]
        self.assertNotIn("notification",message)
        self.assertNotIn("topic",message)
        self.assertEqual(message["token"],PROFILE["token"])
        data=message["data"]
        self.assertEqual(data["tag"],"aviso-valor26-"+KEY)
        self.assertEqual(data["hash"],"#prensa17?id="+PID)
        self.assertEqual(data["device"],DEVICE)
        self.assertIn("Nombre autorizado · 3 estrellas · Título real · 31/12/2026, 10:35:28",data["body"])
        self.db.items[f"valor24/{TARGET}/publicas/{KEY}"]["stars"]=5
        self.db.rows["actividad26"][KEY]["stars"]=5
        self.check(0)
        self.request.assert_called_once()
    def test_preferences_and_context(self):
        for changed in ({"enabled":False},{"ratings":False},{"quiet":[TARGET]},
                        {"blocked":["slug-"+SOURCE]},{"own":[KEY]}):
            self.db.users={DEVICE:dict(PROFILE,prefs={**PROFILE["prefs"],**changed})}
            self.check(0)
        for changed in ({"at":NOW+timedelta(seconds=1)},{"token":""},{"platform":"unknown"},{"uid":"otro"}):
            self.db.users={DEVICE:{**PROFILE,**changed}}
            self.check(0)
        self.db.users={DEVICE:dict(PROFILE,uid="otro",prefs=dict(PROFILE["prefs"],targets=[TARGET]))}
        self.db.forbidden={"ajenoPush26/"+TARGET+"/cuentas/otro/evento/"+KEY}
        self.check(0)
        self.db.forbidden.clear()
        self.check(1)
    def test_admin_permissions(self):
        self.db.users={DEVICE:dict(PROFILE,uid="moderador",prefs=dict(PROFILE["prefs"],admin=True))}
        self.db.forbidden={"permisoPush26/moderador/tipo/moderacion"}
        self.check(0)
        self.db.forbidden.clear()
        self.check(1)
    def test_hidden(self):
        self.db.items["prensa17/"+PID]["estado"]="draft"
        self.check(0)
        self.db.items["prensa17/"+PID]["estado"]="published"
        self.db.items[f"valor24/{TARGET}/publicas/{KEY}"]["stars"]=1
        self.check(0)
        del self.db.items[f"valor24/{TARGET}/publicas/{KEY}"]
        self.check(0)
        self.assertFalse(self.db.devices_called)
    def test_stale(self):
        self.db.rows["actividad26"][KEY]["at"]=NOW-timedelta(days=1)
        self.check(0)
        self.assertFalse(self.db.devices_called)
    def test_reply(self):
        self.db.rows={"actividad164":{NOTE:{"target":TARGET,"at":NOW}}}
        self.db.users={DEVICE:dict(PROFILE,uid="responsable"),"b"*32:dict(PROFILE,uid="otro"),
                       "c"*32:dict(PROFILE,uid="remitente",prefs=dict(PROFILE["prefs"],targets=[TARGET]))}
        self.check(1)
        data=json.loads(self.request.call_args.args[2])["message"]["data"]
        self.assertEqual(data["uid"],"responsable")
        self.assertEqual(data["category"],"respuestas")
        self.assertIn("Miembro MMM",data["body"])
        self.assertNotIn("Contenido de prueba",data["body"])
        self.assertNotIn("Nombre no público",data["body"])
    def test_reactions(self):
        self.db.rows={"reacciones26":{PID:{"key":"amen","slug":"","name":"Miembro MMM","at":NOW}}}
        self.db.users={DEVICE:PROFILE,"d"*32:dict(PROFILE,uid="moderador",prefs=dict(PROFILE["prefs"],admin=True))}
        self.check(1)
        self.db.rows["reacciones26"][PID]["key"]=""
        self.check(0)
    def test_failed_ambiguous(self):
        self.request.side_effect=push.Denied("HTTP 503")
        self.assertEqual(self.cycle()["failed"],1)
        self.check(0)
        self.request.assert_called_once()
    def test_claim_atomic(self):
        db=Mock()
        db.post.return_value={"writeResults":[{"updateTime":"now"}]}
        self.request.side_effect=push.Denied("HTTP 404")
        inbox=push.Inbox(db)
        self.assertTrue(inbox.claim("e"*64))
        self.assertFalse(inbox.claim("e"*64))
        write=db.post.call_args.args[1]["writes"][0]
        self.assertEqual(write["currentDocument"],{"exists":False})
        self.assertEqual(write["updateTransforms"][0]["setToServerValue"],"REQUEST_TIME")
    def test_no_leaks(self):
        with patch.object(sys,"argv",["push26.py","--publish"]),patch.dict(push.os.environ,
                {"MMM_SEND_TOKEN":"privado","MMM_DIRECTOS_CONFIG":"no-es-JSON"}),patch("sys.stderr",new_callable=io.StringIO) as log:
            self.assertEqual(push.main(),1)
            self.assertNotIn("privado",log.getvalue())
            self.assertNotIn("no-es-JSON",log.getvalue())
            self.request.assert_not_called()

if __name__=="__main__":
    unittest.main()
