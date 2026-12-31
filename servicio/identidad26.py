"""Credencial efímera del job de entrega de avisos. No escribe claves en el disco."""
import os,json,sys,urllib.parse
from monitor_store25 import request,Denied,PROJECT
target='projects/441679288886/locations/global/workloadIdentityPools/mmm-avisos-26/providers/github-mmm'
account='mmm-avisos-26@mmm-guinea-ecuatorial.iam.gserviceaccount.com'
def post(url,body,access=None):
    hdr={'Content-Type':'application/json'}
    if access:hdr['Authorization']='Bearer '+access
    return request(url,hdr,json.dumps(body).encode())
def issue():
    u=os.environ.pop('ACTIONS_ID_TOKEN_REQUEST_URL')
    token=os.environ.pop('ACTIONS_ID_TOKEN_REQUEST_TOKEN')
    parsed=urllib.parse.urlsplit(u)
    if parsed.scheme!='https' or not (parsed.hostname or '').endswith('.actions.githubusercontent.com'):
        raise Denied('Origen de identidad inesperado')
    identity=request(u+'&audience='+urllib.parse.quote('https://iam.googleapis.com/'+target,safe=''),{'Authorization':'Bearer '+token})['value']
    federation=post('https://sts.googleapis.com/v1/token',dict(audience='//iam.googleapis.com/'+target,
      grantType='urn:ietf:params:oauth:grant-type:token-exchange',requestedTokenType='urn:ietf:params:oauth:token-type:access_token',
      scope='https://www.googleapis.com/auth/cloud-platform',subjectTokenType='urn:ietf:params:oauth:token-type:jwt',subjectToken=identity))
    return post('https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/'+account+':generateAccessToken',
        {'scope':['https://www.googleapis.com/auth/firebase.messaging'],'lifetime':'480s'},federation['access_token'])['accessToken']
if __name__=='__main__':
    try:
        access=issue()
        if sys.argv[1:]==['--validate']:
            post('https://fcm.googleapis.com/v1/projects/'+PROJECT+'/messages:send',{'validate_only':True,'message':{'topic':'mmm-validacion-sin-entrega','data':{'tipo':'validacion'}}},access)
            print('FCM aceptó la solicitud de validación sin entrega.')
        elif sys.argv[1:]==['--publish']:
            os.environ['MMM_SEND_TOKEN']=access
            import push26
            sys.exit(push26.main())
        else:sys.exit(2)
    except Exception as e:
        code=str(e) if isinstance(e,Denied) and str(e).startswith('HTTP ') else type(e).__name__
        print('No se pudo confirmar la conexión de mensajería.',code);sys.exit(1)
