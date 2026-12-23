#!/usr/bin/env python3
"""NOIR PALACE: local-only virtual credit lounge, with SQLite accounts."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit
from collections import defaultdict,deque
from threading import Lock
import argparse,hashlib,hmac,json,os,re,secrets,sqlite3,time,webbrowser,base64,binascii,struct,zlib
from game_rules import fresh,validate_transition,Invalid,require,now_ms
from vip_engine import VIP, public_state, command as vip_command

ROOT=Path(__file__).resolve().parent
DB=ROOT/'noir_palace.sqlite3'
COOKIE='np_session';SESSION_SECONDS=7*24*3600;MAX_BODY=12*1024*1024
ATTEMPTS=defaultdict(deque);ATTEMPT_LOCK=Lock()
EMAIL=re.compile(r'^[^\s@<>]+@[^\s@<>]+\.[^\s@<>.]+$')

def db():
    c=sqlite3.connect(DB,timeout=8,isolation_level=None);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA busy_timeout=8000');return c

def init_db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, username TEXT NOT NULL, email TEXT NOT NULL UNIQUE, salt BLOB NOT NULL, verifier BLOB NOT NULL, created INTEGER NOT NULL, state TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS sessions(token_hash BLOB PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, expires INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS sessions_account ON sessions(account_id);
        CREATE TABLE IF NOT EXISTS balance_events(account_id INTEGER NOT NULL REFERENCES accounts(id), event_id TEXT NOT NULL, kind TEXT NOT NULL, amount INTEGER NOT NULL, occurred INTEGER NOT NULL, PRIMARY KEY(account_id,event_id));
        CREATE TABLE IF NOT EXISTS requests(account_id INTEGER NOT NULL REFERENCES accounts(id), request_id TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(account_id,request_id));''')
        columns={r['name'] for r in c.execute('PRAGMA table_info(accounts)')}
        if 'photo' not in columns:c.execute('ALTER TABLE accounts ADD COLUMN photo BLOB')
        c.execute('''CREATE TABLE IF NOT EXISTS session_history(id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, token_hash BLOB NOT NULL UNIQUE, started INTEGER NOT NULL, device TEXT NOT NULL, event TEXT NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS session_history_account ON session_history(account_id,started DESC)')
    try:os.chmod(DB,0o600)
    except OSError:pass

def jsondump(v):return json.dumps(v,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def hash_password(p,s):return hashlib.scrypt(p.encode('utf-8'),salt=s,n=32768,r=8,p=1,maxmem=128*1024*1024,dklen=64)
def digest(token):return hashlib.sha256(token.encode('ascii')).digest()
def normalize_email(raw):
    email=raw.strip().casefold() if isinstance(raw,str) else ''
    return email if len(email)<=254 and EMAIL.fullmatch(email) else None

def session_token(c,aid,device='',event='login'):
    token=secrets.token_urlsafe(32);c.execute('DELETE FROM sessions WHERE expires<=?',(int(time.time()),));c.execute('INSERT INTO sessions VALUES(?,?,?)',(digest(token),aid,int(time.time())+SESSION_SECONDS));c.execute('INSERT INTO session_history(account_id,token_hash,started,device,event) VALUES(?,?,?,?,?)',(aid,digest(token),now_ms(),device[:180],event));return token

def state_payload(account,state,revision):
    when=now_ms();p=state.get('pending');clock=None
    if p and p['game']=='rocket':
        d=p['data']
        # The visible multiplier is bounded by the most recently confirmed server value.
        # Neither the future stop nor an unconfirmed higher quote is sent.
        clock={'roundId':p['id'],'pct':min(d['stop']-1,100+max(0,when-d['launchAt'])//70)}
    return {'account':account,'state':public_state(state),'revision':revision,'serverTime':when,'vipClock':clock}
def public(row):return state_payload({'username':row['username'],'created':row['created'],'email':row['email']},json.loads(row['state']),row['revision'])
def profile_payload(c,a,token):
    current=digest(token);photo=a['photo']
    history=c.execute('''SELECT h.started,h.device,h.event,h.token_hash,CASE WHEN s.expires>? THEN 1 ELSE 0 END AS active
        FROM session_history h LEFT JOIN sessions s ON h.token_hash=s.token_hash WHERE h.account_id=? ORDER BY h.id DESC LIMIT 50''',(int(time.time()),a['id'])).fetchall()
    return {'username':a['username'],'displayName':json.loads(a['state'])['settings']['name'],'email':a['email'],'created':a['created'],
            'photo':('data:image/png;base64,'+base64.b64encode(photo).decode('ascii')) if photo else None,
            'sessions':[{'started':r['started'],'device':r['device'],'event':r['event'],'active':bool(r['active']),'current':r['token_hash']==current} for r in history]}
def decode_photo(value):
    # Browser decodes the chosen bitmap and rasterizes to a bounded 256px PNG.
    require(isinstance(value,str) and value.startswith('data:image/png;base64,') and len(value)<=720000,'INVALID_PHOTO')
    try:raw=base64.b64decode(value.split(',',1)[1],validate=True)
    except (ValueError,binascii.Error):raise Invalid('INVALID_PHOTO')
    require(45<=len(raw)<=524288 and raw.startswith(b'\x89PNG\r\n\x1a\n'),'INVALID_PHOTO')
    pos=8;header=None;compressed=[];ended=False
    while pos+12<=len(raw):
        n=struct.unpack_from('>I',raw,pos)[0];kind=raw[pos+4:pos+8];require(n<=524288 and pos+12+n<=len(raw),'INVALID_PHOTO')
        data=raw[pos+8:pos+8+n];crc=struct.unpack_from('>I',raw,pos+8+n)[0]
        require(zlib.crc32(kind+data)&0xffffffff==crc,'INVALID_PHOTO')
        if kind==b'IHDR':
            require(header is None and pos==8 and n==13,'INVALID_PHOTO');header=struct.unpack('>IIBBBBB',data)
            w,h,depth,color,comp,filt,interlace=header
            require(1<=w<=256 and 1<=h<=256 and depth==8 and color in (2,6) and comp==filt==interlace==0,'INVALID_PHOTO')
        elif kind==b'IDAT':require(header is not None,'INVALID_PHOTO');compressed.append(data)
        elif kind==b'IEND':require(n==0,'INVALID_PHOTO');ended=True;pos+=12;break
        else:require(kind in (b'sRGB',b'gAMA',b'cHRM',b'pHYs'),'INVALID_PHOTO')
        pos+=12+n
    require(ended and pos==len(raw) and header and compressed,'INVALID_PHOTO')
    w,h,depth,color,*_=header;expected=h*(1+w*(4 if color==6 else 3))
    try:
        decoder=zlib.decompressobj();pixels=decoder.decompress(b''.join(compressed),expected+1)
        require(len(pixels)==expected and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail,'INVALID_PHOTO')
        stride=expected//h;require(all(pixels[i]<=4 for i in range(0,expected,stride)),'INVALID_PHOTO')
    except zlib.error:raise Invalid('INVALID_PHOTO')
    return raw
def account_by_token(c,token):
    if not token:return None
    try:return c.execute('SELECT a.* FROM accounts a JOIN sessions s ON a.id=s.account_id WHERE s.token_hash=? AND s.expires>?',(digest(token),int(time.time()))).fetchone()
    except (UnicodeError,ValueError):return None

def throttle(key,clear=False):
    t=time.monotonic()
    with ATTEMPT_LOCK:
        q=ATTEMPTS[key]
        if clear:q.clear();return True
        while q and q[0]<t-900:q.popleft()
        if len(q)>=10:return False
        q.append(t);return True

class Handler(BaseHTTPRequestHandler):
    server_version='NoirPalaceLocal/1.0'
    def log_message(self,fmt,*args):
        # Never log submitted credentials or API request bodies.
        pass
    def host_allowed(self):
        return self.headers.get('Host','').lower() in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}')
    def cookie_token(self):
        c=SimpleCookie()
        try:c.load(self.headers.get('Cookie',''));return c[COOKIE].value if COOKIE in c else None
        except Exception:return None
    def response(self,status,obj,token=None,clear=False):
        body=jsondump(obj).encode('utf-8');self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer')
        if token:self.send_header('Set-Cookie',f'{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}')
        if clear:self.send_header('Set-Cookie',f'{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0')
        self.end_headers();self.wfile.write(body)
    def error(self,status,code):self.response(status,{'error':code})
    def read_body(self):
        if self.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json':raise Invalid('BAD_REQUEST')
        size=int(self.headers.get('Content-Length','0'));require(0<size<=MAX_BODY,'BAD_REQUEST');data=json.loads(self.rfile.read(size));require(isinstance(data,dict),'BAD_REQUEST');return data
    def do_GET(self):
        if not self.host_allowed():self.error(403,'FORBIDDEN');return
        path=urlsplit(self.path).path
        if path in ('/','/index.html'):
            body=(ROOT/'index.html').read_bytes();self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' https://api.frankfurter.dev; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'");self.end_headers();self.wfile.write(body);return
        if re.fullmatch(r'/covers/(?:slot|roulette|blackjack|poker|tower|chicken|ocean|rocket|car|mini[0-9]{2}|online[0-9]{2})\.webp',path):
            cover=ROOT/path.lstrip('/')
            if not cover.is_file():self.error(404,'NOT_FOUND');return
            body=cover.read_bytes();self.send_response(200);self.send_header('Content-Type','image/webp');self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','public, max-age=86400');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body);return
        if path=='/api/profile':
            with db() as c:
                token=self.cookie_token();a=account_by_token(c,token)
                if not a:self.error(401,'SESSION_EXPIRED');return
                self.response(200,profile_payload(c,a,token));return
        if path=='/api/session':
            with db() as c:
                a=account_by_token(c,self.cookie_token());self.response(200,public(a) if a else {'account':None})
            return
        self.error(404,'NOT_FOUND')
    def do_POST(self):
        if not self.host_allowed() or self.headers.get('X-NP-Request')!='1' or self.headers.get('Origin') not in (None,f'http://{self.headers.get("Host")}') or self.headers.get('Sec-Fetch-Site')=='cross-site':self.error(403,'FORBIDDEN');return
        path=urlsplit(self.path).path
        try:
            data=self.read_body()
            if path=='/api/register':self.register(data)
            elif path=='/api/login':self.login(data)
            elif path=='/api/logout':self.logout()
            elif path=='/api/state':self.write_state(data)
            elif path=='/api/vip':self.write_vip(data)
            elif path=='/api/wallet/credit':self.wallet_credit(data)
            elif path=='/api/profile':self.write_profile(data)
            elif path=='/api/password':self.change_password(data)
            elif path=='/api/sessions/revoke':self.revoke_sessions(data)
            else:self.error(404,'NOT_FOUND')
        except Invalid as e:self.error(400,str(e))
        except (json.JSONDecodeError,UnicodeError,ValueError,TypeError,KeyError,IndexError,OverflowError,AttributeError):self.error(400,'BAD_REQUEST')
        except sqlite3.IntegrityError:self.error(409,'DUPLICATE_OPERATION')
        except sqlite3.OperationalError:self.error(503,'SERVER_BUSY')
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:
            print('Server request failed:',type(e).__name__);self.error(500,'SERVER_ERROR')
    def register(self,data):
        name=data.get('username','');name=name.strip() if isinstance(name,str) else '';email=normalize_email(data.get('email'));password=data.get('password');confirm=data.get('confirm')
        require(3<=len(name)<=30 and not any(ord(ch)<32 for ch in name),'INVALID_USERNAME');require(email is not None,'INVALID_EMAIL');require(isinstance(password,str) and 10<=len(password)<=128,'INVALID_PASSWORD');require(password==confirm,'PASSWORD_MISMATCH')
        if not throttle(('register',self.client_address[0])):self.error(429,'RATE_LIMIT');return
        lang=data.get('language','tr');require(lang in ('tr','fr','en'),'BAD_REQUEST');salt=secrets.token_bytes(16);verifier=hash_password(password,salt);state=fresh(name,lang)
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM accounts WHERE email=?',(email,)).fetchone():c.rollback();self.error(409,'EMAIL_EXISTS');return
            aid=c.execute('INSERT INTO accounts(username,email,salt,verifier,created,state) VALUES(?,?,?,?,?,?)',(name,email,salt,verifier,state['created'],jsondump(state))).lastrowid
            old=self.cookie_token()
            if old:c.execute('DELETE FROM sessions WHERE token_hash=?',(digest(old),))
            token=session_token(c,aid,self.headers.get('User-Agent','')[:180],'register');a=c.execute('SELECT * FROM accounts WHERE id=?',(aid,)).fetchone();c.commit();self.response(201,public(a),token)
    def login(self,data):
        email=normalize_email(data.get('email'));p=data.get('password');require(email is not None,'INVALID_EMAIL');require(isinstance(p,str) and 1<=len(p)<=128,'BAD_PASSWORD');key=('login',self.client_address[0],email)
        if not throttle(key) or not throttle(('login_ip',self.client_address[0])):self.error(429,'RATE_LIMIT');return
        with db() as c:
            a=c.execute('SELECT * FROM accounts WHERE email=?',(email,)).fetchone()
            # Equal-cost password calculation even for an unknown account; never log the input.
            calculated=hash_password(p,a['salt'] if a else b'\x00'*16)
            if not a:self.error(404,'ACCOUNT_NOT_FOUND');return
            if not hmac.compare_digest(calculated,a['verifier']):self.error(401,'BAD_PASSWORD');return
            c.execute('BEGIN IMMEDIATE');old=self.cookie_token()
            if old:c.execute('DELETE FROM sessions WHERE token_hash=?',(digest(old),))
            token=session_token(c,a['id'],self.headers.get('User-Agent','')[:180],'login');a=c.execute('SELECT * FROM accounts WHERE id=?',(a['id'],)).fetchone();c.commit();throttle(key,True);throttle(('login_ip',self.client_address[0]),True);self.response(200,public(a),token)
    def logout(self):
        token=self.cookie_token()
        if token:
            with db() as c:c.execute('DELETE FROM sessions WHERE token_hash=?',(digest(token),))
        self.response(200,{'ok':True},clear=True)
    def write_profile(self,data):
        from game_rules import integer
        username=data.get('username');display=data.get('displayName');rev=data.get('revision')
        require(isinstance(username,str) and 3<=len(username.strip())<=30 and not any(ord(ch)<32 for ch in username),'INVALID_USERNAME')
        require(isinstance(display,str) and 1<=len(display.strip())<=30 and not any(ord(ch)<32 for ch in display),'INVALID_DISPLAY_NAME')
        require(integer(rev),'BAD_REQUEST')
        photo=decode_photo(data['photo']) if 'photo' in data and data['photo'] is not None else None
        with db() as c:
            c.execute('BEGIN IMMEDIATE');token=self.cookie_token();a=account_by_token(c,token)
            if not a:c.rollback();self.error(401,'SESSION_EXPIRED');return
            if rev!=a['revision']:c.rollback();self.error(409,'STATE_CONFLICT');return
            state=json.loads(a['state']);state['settings']['name']=display.strip()
            c.execute('UPDATE accounts SET username=?,state=?,revision=revision+1,photo=? WHERE id=?',(username.strip(),jsondump(state),photo if 'photo' in data else a['photo'],a['id']))
            updated=c.execute('SELECT * FROM accounts WHERE id=?',(a['id'],)).fetchone();c.commit()
            self.response(200,{**public(updated),'profile':profile_payload(c,updated,token)})
    def change_password(self,data):
        current=data.get('current');new=data.get('new');confirm=data.get('confirm')
        require(isinstance(current,str) and 1<=len(current)<=128,'BAD_PASSWORD')
        require(isinstance(new,str) and 10<=len(new)<=128,'INVALID_PASSWORD');require(new==confirm,'PASSWORD_MISMATCH')
        require(new!=current,'PASSWORD_SAME')
        with db() as c:
            token=self.cookie_token();a=account_by_token(c,token)
            if not a:self.error(401,'SESSION_EXPIRED');return
            key=('password',a['id'])
            if not throttle(key):self.error(429,'RATE_LIMIT');return
            if not hmac.compare_digest(hash_password(current,a['salt']),a['verifier']):self.error(401,'BAD_PASSWORD');return
            salt=secrets.token_bytes(16);verifier=hash_password(new,salt)
            c.execute('BEGIN IMMEDIATE');fresh_account=account_by_token(c,token)
            if not fresh_account or fresh_account['verifier']!=a['verifier']:c.rollback();self.error(409,'STATE_CONFLICT');return
            c.execute('UPDATE accounts SET salt=?,verifier=? WHERE id=?',(salt,verifier,a['id']))
            c.execute('DELETE FROM sessions WHERE account_id=? AND token_hash<>?',(a['id'],digest(token)));c.commit();throttle(key,True)
            self.response(200,{'ok':True})
    def revoke_sessions(self,data):
        with db() as c:
            c.execute('BEGIN IMMEDIATE');token=self.cookie_token();a=account_by_token(c,token)
            if not a:c.rollback();self.error(401,'SESSION_EXPIRED');return
            deleted=c.execute('DELETE FROM sessions WHERE account_id=? AND token_hash<>?',(a['id'],digest(token))).rowcount;c.commit()
            self.response(200,{'ok':True,'revoked':deleted})
    def wallet_credit(self,data):
        """Grant *free, non-redeemable virtual credits*. No payment provider or real-money transaction."""
        from game_rules import valid_id,integer
        require(set(data)=={'requestId','amount'},'BAD_REQUEST')
        rid=data['requestId'];amount=data['amount']
        require(valid_id(rid) and integer(amount,100,250000),'INVALID_AMOUNT')
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            a=account_by_token(c,self.cookie_token())
            if not a:c.rollback();self.error(401,'SESSION_EXPIRED');return
            aid=a['id'];state=json.loads(a['state']);ledger=state.get('npWalletLedger',[])
            prior=next((r for r in ledger if r.get('id')==rid),None)
            if prior:
                c.rollback()
                if prior.get('amount')!=amount or prior.get('method')!='credit' or prior.get('status')!='recorded':
                    self.error(409,'REQUEST_MISMATCH');return
                self.response(200,{**public(a),'credit':prior,'replayed':True});return
            # Legacy ledger IDs and the immutable event constraint share the same namespace.
            if c.execute('SELECT 1 FROM balance_events WHERE account_id=? AND event_id=?',(aid,'credit:'+rid)).fetchone():
                c.rollback();self.error(409,'REQUEST_MISMATCH');return
            if state.get('pending') is not None:c.rollback();self.error(409,'ROUND_OPEN');return
            before=state['balance'];after=before+amount
            require(integer(before) and integer(after) and len(ledger)<100000,'WALLET_LIMIT')
            when=now_ms();settings=state['settings']
            row={'id':rid,'time':when,'amount':amount,'method':'credit','status':'recorded','before':before,'after':after,'currency':settings['currency'],'rate':settings['fx']['rate']}
            state['balance']=after;state['npWalletLedger']=[*ledger,row]
            state['walletLog']=[*state['walletLog'],{'id':rid,'time':when,'amount':amount,'label':'Sanal kredi paketi'}][-30:]
            c.execute('INSERT INTO balance_events VALUES(?,?,?,?,?)',(aid,'credit:'+rid,'virtual_credit',amount,when))
            c.execute('UPDATE accounts SET state=?,revision=revision+1 WHERE id=?',(jsondump(state),aid))
            updated=c.execute('SELECT * FROM accounts WHERE id=?',(aid,)).fetchone()
            c.commit()
            self.response(200,{**public(updated),'credit':row,'replayed':False})

    def write_state(self,data):
        from game_rules import valid_id,integer
        rid=data.get('requestId');rev=data.get('revision');candidate=data.get('state');require(valid_id(rid) and integer(rev) and isinstance(candidate,dict),'BAD_REQUEST')
        with db() as c:
            c.execute('BEGIN IMMEDIATE');a=account_by_token(c,self.cookie_token())
            if not a:c.rollback();self.error(401,'SESSION_EXPIRED');return
            aid=a['id'];prev=c.execute('SELECT revision FROM requests WHERE account_id=? AND request_id=?',(aid,rid)).fetchone()
            if prev:
                c.rollback()
                if prev['revision']==a['revision']:self.response(200,public(a))
                else:self.error(409,'STATE_CONFLICT')
                return
            if rev!=a['revision']:c.rollback();self.error(409,'STATE_CONFLICT');return
            old=json.loads(a['state'])
            require(candidate.get('npWalletLedger',[])==old.get('npWalletLedger',[]),'WALLET_COMMAND_REQUIRED')
            # Account VIP values are read-only to the general snapshot API.
            # Replace the redacted projection only after verifying it is unchanged.
            p=old.get('pending');q=candidate.get('pending')
            if p and p.get('game') in VIP:
                require(q==public_state(old)['pending'],'VIP_COMMAND_REQUIRED')
                candidate['pending']=p
            elif q and isinstance(q,dict) and q.get('game') in VIP:
                require(False,'VIP_COMMAND_REQUIRED')
            new,events=validate_transition(old,candidate)
            for eid,kind,amount in events:c.execute('INSERT INTO balance_events VALUES(?,?,?,?,?)',(aid,eid,kind,amount,int(time.time()*1000)))
            rev+=1;c.execute('UPDATE accounts SET state=?,revision=? WHERE id=?',(jsondump(new),rev,aid));c.execute('INSERT INTO requests VALUES(?,?,?)',(aid,rid,rev));c.commit();self.response(200,state_payload({'username':a['username'],'created':a['created']},new,rev))

    def write_vip(self,data):
        from game_rules import valid_id,integer
        rid=data.get('requestId');rev=data.get('revision')
        require(valid_id(rid) and integer(rev),'BAD_REQUEST')
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            a=account_by_token(c,self.cookie_token())
            if not a:c.rollback();self.error(401,'SESSION_EXPIRED');return
            aid=a['id']
            prev=c.execute('SELECT revision FROM requests WHERE account_id=? AND request_id=?',(aid,rid)).fetchone()
            if prev:
                c.rollback();self.response(200,public(a));return
            if rev!=a['revision']:
                c.rollback();self.error(409,'STATE_CONFLICT');return
            old=json.loads(a['state'])
            new,events=vip_command(old,data,now_ms())
            if new==old:
                c.rollback();self.response(200,public(a));return
            for eid,kind,amount in events:
                c.execute('INSERT INTO balance_events VALUES(?,?,?,?,?)',(aid,eid,kind,amount,now_ms()))
            rev+=1
            c.execute('UPDATE accounts SET state=?,revision=? WHERE id=?',(jsondump(new),rev,aid))
            c.execute('INSERT INTO requests VALUES(?,?,?)',(aid,rid,rev))
            c.commit()
            self.response(200,state_payload({'username':a['username'],'created':a['created']},new,rev))

def main():
    global DB
    parser=argparse.ArgumentParser(description='NOIR PALACE local virtual-credit server');parser.add_argument('--port',type=int,default=8765);parser.add_argument('--db',type=Path,default=DB);parser.add_argument('--no-browser',action='store_true');args=parser.parse_args();DB=args.db.resolve();init_db();server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler);url=f'http://127.0.0.1:{server.server_port}/';print(f'NOIR PALACE: {url}\nVirtual credits only. Close with Ctrl+C.',flush=True)
    if not args.no_browser:webbrowser.open(url)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
if __name__=='__main__':main()
