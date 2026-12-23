"""Server validation for the local virtual-credit game lounge (not a cash gaming system)."""
from collections import Counter
from copy import deepcopy
from statistics import median
import math, re, secrets, time
from datetime import date

RNG=secrets.SystemRandom()
GAMES={'slot','roulette','blackjack','poker','tower','chicken','ocean','rocket','car'} | {f'mini{i:02}' for i in range(1,76)}
VIEWS=GAMES | {'dashboard','history','profile','settings','tournaments'} | {f'online{i:02}' for i in range(76,91)}
P_TOWER=[100,115,135,165,210,270,355];P_CHICKEN=[100,120,145,180,230,300,400]
ROCKET=[110,120,135,150,175,200,250,300,400];OCEAN=[0,0,100,150,230]
RED={1,3,5,7,9,12,14,16,18,19,21,23,25,27,30,32,34,36}
MAX_BALANCE=2**53-1
class Invalid(Exception): pass

def require(ok,message='INVALID_STATE'):
    if not ok: raise Invalid(message)
def integer(x,lo=0,hi=MAX_BALANCE): return type(x) is int and lo<=x<=hi
def numeric(x,lo=-MAX_BALANCE,hi=MAX_BALANCE): return type(x) in (int,float) and math.isfinite(x) and lo<=x<=hi
def now_ms(): return int(time.time()*1000)
def rounded(bet,percent): return (bet*percent+50)//100
def shuffle(xs):
    xs=list(xs); RNG.shuffle(xs);return xs
def new_deck(): return shuffle([{'r':r,'s':s} for s in range(4) for r in range(2,15)])
def valid_id(x): return isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9_-]{8,100}',x) is not None
def fresh(username,language='tr'):
    return {'version':1,'balance':0,'history':[],'walletLog':[],'npWalletLedger':[],'created':now_ms(),'pending':None,'bets':{g:1000 for g in ('slot','roulette','blackjack','poker','tower','chicken','ocean','rocket','car')},'settings':{'currency':'EUR','sound':True,'ambient':False,'volume':50,'motion':'full','minBet':100,'maxBet':50000,'fx':{'rate':55.0132,'kind':'cached','date':'2026-12-22'},'favorite':'','favorites':[],'name':username,'language':language,'theme':'dark','density':'normal','effects':True,'notifications':{'games':True,'tournaments':False,'account':True,'sound':True},'lastView':'dashboard'}}

def validate_settings(s):
    require(isinstance(s,dict));require(s.get('currency') in ('EUR','TRY'));require(s.get('language','tr') in ('tr','fr','en'));require(s.get('lastView','dashboard') in VIEWS)
    require(type(s.get('sound')) is bool and type(s.get('ambient')) is bool and integer(s.get('volume'),0,100));require(s.get('motion') in ('full','low','off'))
    require(integer(s.get('minBet'),1,10_000_000) and integer(s.get('maxBet'),s['minBet'],10_000_000));require(isinstance(s.get('name'),str) and 1<=len(s['name'])<=30)
    require(s.get('favorite','') in GAMES|VIEWS|{''});fav=s.get('favorites',[]);require(isinstance(fav,list) and len(fav)<=99 and all(isinstance(x,str) and x in GAMES|VIEWS for x in fav) and len(set(fav))==len(fav))
    require(s.get('theme','dark') in ('dark','light','palace') and s.get('density','normal') in ('normal','compact') and type(s.get('effects',True)) is bool,'INVALID_PREFERENCES')
    notifications=s.get('notifications',{'games':True,'tournaments':False,'account':True,'sound':True})
    require(isinstance(notifications,dict) and set(notifications)=={'games','tournaments','account','sound'} and all(type(v) is bool for v in notifications.values()),'INVALID_PREFERENCES')
    fx=s.get('fx');require(isinstance(fx,dict) and numeric(fx.get('rate'),.01,100000) and fx.get('kind') in ('manual','cached','live') and isinstance(fx.get('date'),str) and len(fx['date'])<=40)

def build_round(p,when):
    """Commit random results on the server at the time the stake is debited."""
    g=p['game'];d=p.get('data');require(isinstance(d,dict));bet=p['bet'];p=deepcopy(p)
    if g=='slot':d={'symbols':[RNG.randrange(6) for _ in range(3)]}
    elif g=='roulette':
        pick=d.get('pick');require(isinstance(pick,dict));require((pick.get('type')=='number' and integer(pick.get('value'),0,36)) or (pick.get('type')=='color' and pick.get('value') in ('red','black','green')));d={'number':RNG.randrange(37),'pick':pick}
    elif g=='blackjack':d={'deck':new_deck(),'player':[],'dealer':[],'stage':'deal','reveal':False}
    elif g=='poker':d={'deck':new_deck(),'hand':[],'held':[False]*5,'stage':'deal'}
    elif g=='tower':d={'phase':'ready','level':0,'blocks':[{'x':330,'w':300}],'angle':RNG.randrange(628)/100,'motionAt':when}
    elif g=='chicken':d={'phase':'ready','level':0,'seed':RNG.randrange(1_000_000),'startedAt':when}
    elif g=='ocean':d={'phase':'select','choice':-1,'values':shuffle(OCEAN)}
    elif g=='rocket':d={'phase':'flight','stop':RNG.choice(ROCKET),'launchAt':when}
    elif g=='car':
        selected=d.get('selected');require(integer(selected,0,3));order=shuffle(range(4));times=[0]*4
        for pos,c in enumerate(order): times[c]=[4900,5400,5910,6450][pos]+RNG.randrange(150)
        d={'phase':'race','selected':selected,'order':order,'times':times,'goAt':when+3000}
    elif g.startswith('mini'):
        roll=RNG.randrange(100);d={'mode':'quick-mini','multiplier':5 if roll<7 else 3 if roll<17 else 2 if roll<34 else 1.5 if roll<48 else 1 if roll<62 else .5 if roll<78 else 0}
    p['data']=d;p['started']=when;return p

def card_key(c):return (c.get('r'),c.get('s')) if isinstance(c,dict) else None
def card_seq(a):require(isinstance(a,list) and len(a)<=52);require(all(isinstance(c,dict) and integer(c.get('r'),2,14) and integer(c.get('s'),0,3) for c in a));return [card_key(c) for c in a]
def bj_value(hand):
    vals=[11 if c['r']==14 else min(10,c['r']) for c in hand];total=sum(vals);aces=vals.count(11)
    while total>21 and aces:total-=10;aces-=1
    return total

def advance_cards(g,a,b):
    old=card_seq(a['deck']);new=card_seq(b.get('deck'));require(len(new)<=len(old) and new==old[:len(new)]);drawn=list(reversed(old[len(new):]));sa=a['stage'];sb=b.get('stage')
    if g=='blackjack':
        ap,ad=card_seq(a['player']),card_seq(a['dealer']);bp,bd=card_seq(b.get('player')),card_seq(b.get('dealer'))
        require(bp[:len(ap)]==ap and bd[:len(ad)]==ad and len(bp)+len(bd)==len(ap)+len(ad)+len(drawn));require(sb in ('deal','player','dealer'))
        pp=list(ap);dd=list(ad)
        for c in drawn:
            total=len(pp)+len(dd)
            if sa=='deal' and total<4:
                (pp if total%2==0 else dd).append(c)
            elif sa=='dealer' or sb=='dealer':
                require(bj_value([{'r':r,'s':s} for r,s in dd])<17);dd.append(c)
            else:
                require(sa=='player' and bj_value([{'r':r,'s':s} for r,s in pp])<21);pp.append(c)
        require(pp==bp and dd==bd)
        require({'deal':{'deal','player','dealer'},'player':{'player','dealer'},'dealer':{'dealer'}}[sa].__contains__(sb))
        if sb!='deal':require(len(bp)>=2 and len(bd)>=2)
        if sb=='dealer':require(b.get('reveal') is True)
    else:
        ah=card_seq(a['hand']);bh=card_seq(b.get('hand'));held=b.get('held');require(isinstance(held,list) and len(held)==5 and all(type(x)is bool for x in held));require(sb in ('deal','hold','draw','done'))
        if sa=='deal':require(bh==ah+drawn and len(bh)<=5 and sb in ('deal','hold'));require(sb=='deal' or len(bh)==5)
        elif sa=='hold':
            require(not drawn and bh==ah and sb in ('hold','draw'))
            if sb=='draw':require(held==a['held'] and b.get('toReplace')==[i for i,h in enumerate(held) if not h] and b.get('replaced')==[])
        elif sa=='draw':
            require(sb in ('draw','done') and held==a['held'] and b.get('toReplace')==a['toReplace']);prev=a['replaced'];replaced=b.get('replaced');require(isinstance(replaced,list) and replaced[:len(prev)]==prev and replaced==a['toReplace'][:len(replaced)] and len(replaced)-len(prev)==len(drawn));expected=list(ah)
            for i,c in zip(replaced[len(prev):],drawn):expected[i]=c
            require(bh==expected and (sb!='done' or replaced==a['toReplace']))
        else: require(sb=='done' and not drawn and bh==ah)

def tower_plan(d,at,ms):
    last=d['blocks'][-1];x=70+((math.sin((at-d['motionAt'])*(.0018+.00022*d['level'])+d['angle'])+1)/2)*(820-last['w']);left=max(x,last['x']);overlap=max(0,min(x+last['w'],last['x']+last['w'])-left)
    return {'x':x,'w':last['w'],'overlap':overlap,'left':left,'success':overlap>=max(1,last['w']*.28),'at':at,'ms':ms}
def chicken_safe(d,at,ms):
    lane=d['level']+1;direction=1 if lane%2 else -1;speed=.095+lane*.009+(d['seed']%13)*.0015
    return not any(abs(((direction*speed*(at+ms*(.31+i*.064)-d['startedAt'])+(d['seed']*41)%1220+lane*199+k*610)%1220)-130-480)<66 for i in range(7) for k in range(2))
def close_num(a,b,t=.00001):return numeric(a) and numeric(b) and abs(a-b)<=t

def advance_pending(g,a,b,when):
    require(isinstance(b,dict));phase=a.get('phase');nextphase=b.get('phase')
    if g in ('blackjack','poker'):advance_cards(g,a,b);return
    if g in ('slot','roulette','rocket') or g.startswith('mini'):require(a==b);return
    if g=='ocean':
        require(a['values']==b.get('values'))
        if phase=='select':require(nextphase=='reveal' and integer(b.get('choice'),0,4) and integer(b.get('revealAt')) and abs(b['revealAt']-when)<2000 and b.get('revealMs') in (200,450,1050))
        else:require(phase=='reveal' and nextphase=='collect' and a['choice']==b.get('choice') and a['revealAt']==b.get('revealAt') and a['revealMs']==b.get('revealMs') and a['values'][a['choice']]>0 and when+100>=a['revealAt']+a['revealMs'])
        return
    if g=='car':require(phase=='race' and nextphase=='collect' and a['selected']==a['order'][0] and when+100>=a['goAt']+max(a['times']) and all(a[k]==b.get(k) for k in ('selected','order','times','goAt')));return
    if g=='tower':
        if phase=='ready':
            require(nextphase=='drop' and all(a[k]==b.get(k) for k in ('level','blocks','motionAt','angle')));q=b.get('plan');require(isinstance(q,dict) and integer(q.get('at')) and abs(q['at']-when)<1500 and q.get('ms') in (180,260,460));exp=tower_plan(a,q['at'],q['ms']);require(all(close_num(q.get(k),exp[k],.0001) for k in ('x','w','overlap','left')) and q.get('success') is exp['success']);return
        q=a['plan'];require(phase=='drop' and nextphase=='ready' and q['success'] and a['level']<5 and when+100>=q['at']+q['ms'] and b.get('level')==a['level']+1 and b.get('blocks')==[*a['blocks'],{'x':q['left'],'w':q['overlap']}] and numeric(b.get('angle'),0,6.28) and integer(b.get('motionAt')) and abs(b['motionAt']-when)<2000);return
    if g=='chicken':
        require(all(a[k]==b.get(k) for k in ('seed','startedAt')))
        if phase=='ready':
            q=b.get('plan');require(nextphase=='cross' and b.get('level')==a['level'] and isinstance(q,dict) and integer(q.get('at')) and abs(q['at']-when)<1500 and q.get('ms')==650 and q.get('safe') is chicken_safe(a,q['at'],650));return
        q=a['plan'];require(phase=='cross' and nextphase=='ready' and q['safe'] and a['level']<5 and b.get('level')==a['level']+1 and when+100>=q['at']+q['ms']);return
    raise Invalid()

def poker_multiplier(hand):
    require(len(hand)==5);ranks=sorted(c['r'] for c in hand);cnt=Counter(ranks);groups=sorted(cnt.values(),reverse=True);flush=len({c['s'] for c in hand})==1;straight=len(cnt)==5 and (ranks[-1]-ranks[0]==4 or ranks==[2,3,4,5,14])
    if flush and straight:return 250 if ranks[0]==10 else 50
    if groups[0]==4:return 25
    if groups==[3,2]:return 9
    if flush:return 6
    if straight:return 4
    if groups[0]==3:return 3
    if groups[:2]==[2,2]:return 2
    return 1 if any(r>=11 and c==2 for r,c in cnt.items()) else 0

def payout(p,row,when):
    g=p['game'];d=p['data'];bet=p['bet']
    if g=='slot':
        s=d['symbols'];n=len(set(s));return rounded(bet,[3000,1800,1400,800,600,500][s[0]] if n==1 else 150 if n==2 else 0)
    if g=='roulette':
        n=d['number'];pick=d['pick'];color='green' if n==0 else 'red' if n in RED else 'black';win=(n==pick['value'] if pick['type']=='number' else color==pick['value']);return bet*(36 if pick['type']=='number' or pick['value']=='green' else 2) if win else 0
    if g=='blackjack':
        require(d['stage']=='dealer' and len(d['player'])>=2 and len(d['dealer'])>=2);pv,qv=bj_value(d['player']),bj_value(d['dealer']);pn,pdn=pv==21 and len(d['player'])==2,qv==21 and len(d['dealer'])==2
        require(pv>21 or pn or pdn or qv>=17)
        return 0 if pv>21 else bet if pn and pdn else rounded(bet,250) if pn else 0 if pdn else bet*2 if qv>21 or pv>qv else bet if pv==qv else 0
    if g=='poker':require(d['stage']=='done');return bet*poker_multiplier(d['hand'])
    if g.startswith('mini'):return rounded(bet,int(d['multiplier']*100))
    if g=='ocean':
        require(d['phase'] in ('reveal','collect') and integer(d['choice'],0,4));pct=d['values'][d['choice']];require((pct==0 and d['phase']=='reveal' and when+100>=d['revealAt']+d['revealMs']) or (pct>0 and d['phase']=='collect'));return rounded(bet,pct)
    if g=='car':require(when+100>=d['goAt']+max(d['times']));win=d['selected']==d['order'][0];require((win and d['phase']=='collect') or (not win and d['phase']=='race'));return bet*4 if win else 0
    if g=='rocket':
        t=row.get('time');require(integer(t) and abs(t-when)<2000);pct=100+math.floor(max(0,t-d['launchAt'])/70)
        if pct>=d['stop']:return 0
        m=row.get('multiplier');require(numeric(m,1,4) and abs(m*100-pct)<1.001 and round(m*100)<d['stop']);return rounded(bet,round(m*100))
    if g in ('tower','chicken'):
        table=P_TOWER if g=='tower' else P_CHICKEN
        if d['phase']=='ready':return rounded(bet,table[d['level']])
        q=d['plan'];require(when+100>=q['at']+q['ms']);ok=q['success'] if g=='tower' else q['safe'];require(not ok or d['level']==5);return rounded(bet,table[6]) if ok else 0
    raise Invalid()

def validate_transition(old,new,when=None):
    """Return canonical snapshot + immutable event IDs; never trust submitted balance."""
    when=when or now_ms();require(isinstance(new,dict) and new.get('version')==1 and new.get('created')==old['created']);n=deepcopy(new)
    require(integer(n.get('balance')) and isinstance(n.get('history'),list) and isinstance(n.get('walletLog'),list) and isinstance(n.get('npWalletLedger',[]),list));validate_settings(n.get('settings'))
    bets=n.get('bets');require(isinstance(bets,dict) and all(k in GAMES|VIEWS and integer(v,1,10_000_000) for k,v in bets.items()))
    oldh=old['history'];newh=n['history'];oldw=old['walletLog'];neww=n['walletLog'];oldl=old.get('npWalletLedger',[]);newl=n.get('npWalletLedger',[]);p=old.get('pending');q=n.get('pending');balance=old['balance'];events=[]
    require(len(neww)<=30);require(len(newh)<=100000 and len(newl)<=100000)
    if p is None and q is not None:
        require(isinstance(q,dict) and valid_id(q.get('id')) and q.get('game') in GAMES and integer(q.get('bet'),old['settings']['minBet'],old['settings']['maxBet']) and q['bet']<=balance);require(newh==oldh and neww==oldw and newl==oldl and n.get('lastBonus')==old.get('lastBonus'));balance-=q['bet'];n['pending']=build_round(q,when);events.append(('round:'+q['id'],'stake',-q['bet']))
    elif p is not None and q is not None:
        require(isinstance(q,dict) and all(p[k]==q.get(k) for k in ('id','game','bet','started')) and newh==oldh and neww==oldw and newl==oldl and n.get('lastBonus')==old.get('lastBonus'))
        if p['data']!=q.get('data'):advance_pending(p['game'],p['data'],q.get('data'),when)
    elif p is not None and q is None:
        require(neww==oldw and newl==oldl and n.get('lastBonus')==old.get('lastBonus') and len(newh)==len(oldh)+1 and newh[:-1]==oldh);r=newh[-1];require(isinstance(r,dict) and r.get('id')==p['id'] and r.get('game')==p['game'] and r.get('bet')==p['bet'] and integer(r.get('payout')) and isinstance(r.get('detail'),str) and len(r['detail'])<=300)
        expected=payout(p,r,when);require(integer(expected) and r['payout']==expected,'INVALID_PAYOUT');balance+=expected;r['time']=when;events.append(('settle:'+p['id'],'settlement',expected))
    elif n.get('lastBonus')!=old.get('lastBonus'):
        day=date.today().isoformat();require(n.get('lastBonus')==day and old.get('lastBonus')!=day and newh==oldh and newl==oldl and len(neww)>0);r=neww[-1];require(isinstance(r,dict) and r.get('amount')==10000 and r.get('label')=='Günlük VIP hediyesi' and valid_id(r.get('id')) and neww==[*oldw,r][-30:]);balance+=10000;events.append(('bonus:'+day,'daily_virtual_credit',10000))
    else:
        require(neww==oldw and newl==oldl and n.get('lastBonus')==old.get('lastBonus'))
        require(newh==oldh or newh==[])
        if n['balance']==0 and newh==[] and balance>0:events.append(('reset:'+secrets.token_hex(16),'virtual_reset',-balance));balance=0
    require(integer(balance) and n['balance']==balance,'INVALID_BALANCE')
    # Only the verified fields are retained; disallow credentials or unrelated data in the game snapshot.
    return {k:n[k] for k in ('version','balance','history','walletLog','npWalletLedger','created','pending','bets','settings','lastBonus') if k in n},events
