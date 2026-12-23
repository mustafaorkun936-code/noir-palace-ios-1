"""Authoritative, virtual-credit-only VIP round commands.

Client supplies intent, not outcome, multiplier, balance or timestamps.
All values are integer EUR cents. Clock and randomness are owned by server.
"""
from copy import deepcopy
import uuid, math
from game_rules import (RNG, P_TOWER, P_CHICKEN, MAX_BALANCE, require,
                        integer, rounded, build_round, tower_plan)
VIP = frozenset(('tower','chicken','ocean','rocket','car'))
NAMES = ('Aurum','Violet','Azure','Crimson')

def public_state(state):
    """Hide unchosen treasure contents and the future rocket stop."""
    state = deepcopy(state)
    p=state.get('pending')
    if p and p['game'] in VIP:
        d=p['data']
        if p['game']=='rocket':
            d.pop('stop',None)
        elif p['game']=='ocean':
            values=d['values']
            d['values']=[v if d['phase']=='collect' and i==d['choice'] else None
                         for i,v in enumerate(values)]
    return state

def chicken_safe_exact(d,at,ms=650):
    """Continuous horizontal collision during the crossing danger interval."""
    lane=d['level']+1
    direction=1 if lane%2 else -1
    speed=.095+lane*.009+(d['seed']%13)*.0015
    for k in range(2):
        base=(d['seed']*41)%1220+lane*199+k*610
        x1=direction*speed*(at+ms*.31-d['startedAt'])+base
        x2=direction*speed*(at+ms*.694-d['startedAt'])+base
        lo,hi=sorted((x1,x2))
        if math.ceil((lo-676)/1220)<=math.floor((hi-544)/1220):
            return False
    return True

def pct_at(d,when):
    return 100+max(0,when-d['launchAt'])//70

def _finish(s,p,pct,detail,visual,when,events,**extra):
    amount=rounded(p['bet'],pct)
    total=s['balance']+amount
    require(integer(total),'INVALID_BALANCE')
    require(not any(r['id']==p['id'] for r in s['history']),'DUPLICATE_OPERATION')
    # Terminal visual contains only the outcome needed for the finished animation.
    if p['game']=='ocean':
        ch=visual['choice'];visual['values']=[v if i==ch else None for i,v in enumerate(visual['values'])]
    row={'id':p['id'],'time':when,'game':p['game'],'bet':p['bet'],
         'payout':amount,'detail':detail,'multiplier':pct/100,
         'balanceBeforeBet':p.get('balanceBeforeBet',s['balance']+p['bet']),
         'balanceAfter':total,'status':'win' if amount>p['bet'] else 'loss' if amount<p['bet'] else 'push',
         'vipVisual':visual,**extra}
    s['balance']=total
    s['history'].append(row)
    s['pending']=None
    events.append(('settle:'+p['id'],'settlement',amount))

def _advance(s,when,events):
    p=s['pending'];g=p['game'];d=p['data'];phase=d['phase']
    if g=='tower' and phase=='drop':
        q=d['plan']
        if when<q['at']+q['ms']:return
        if not q['success']:
            _finish(s,p,0,'Blok hizalanamadı',{**d,'phase':'ended','failed':True},when,events,level=d['level'])
        else:
            nxt={**d,'phase':'ready','level':d['level']+1,'blocks':[*d['blocks'],{'x':q['left'],'w':q['overlap']}],
                 'angle':RNG.randrange(628)/100,'motionAt':when}
            nxt.pop('plan',None)
            if nxt['level']==6:
                _finish(s,p,P_TOWER[6],'Kule tamamlandı',{**nxt,'phase':'ended'},when,events,level=6)
            else:p['data']=nxt
    elif g=='chicken' and phase=='cross':
        q=d['plan']
        if when<q['at']+q['ms']:return
        if not q['safe']:
            _finish(s,p,0,'Araçla temas',{**d,'phase':'ended','collision':True},when,events,level=d['level'])
        elif d['level']==5:
            _finish(s,p,P_CHICKEN[6],'Yol tamamlandı',{**d,'level':6,'phase':'ended'},when,events,level=6)
        else:
            p['data']={**d,'phase':'ready','level':d['level']+1}
            p['data'].pop('plan',None)
    elif g=='ocean' and phase=='reveal' and when>=d['revealAt']+d['revealMs']:
        if d['values'][d['choice']]>0:
            d['phase']='collect'
        else:_finish(s,p,0,'Boş sandık',{**d,'phase':'ended'},when,events,chest=d['choice'])
    elif g=='rocket' and pct_at(d,when)>=d['stop']:
        _finish(s,p,0,'Roket durdu · %.2f×'%(d['stop']/100),
                {**d,'phase':'ended','crashed':True,'cashAt':d['launchAt']+(d['stop']-100)*70},
                when,events,stop=d['stop']/100)
    elif g=='car' and phase=='race' and when>=d['goAt']+max(d['times']):
        if d['selected']==d['order'][0]:
            d['phase']='collect'
        else:_finish(s,p,0,'P1 · '+NAMES[d['order'][0]],{**d,'phase':'ended'},when,events,selected=d['selected'],order=d['order'])

def command(old,req,when):
    """Return canonical state and its ledger events. Never mutate old."""
    s=deepcopy(old);events=[]
    g=req.get('game');action=req.get('action')
    require(g in VIP and action in ('start','action','choose','cash','tick'),'BAD_REQUEST')
    require(set(req)<= {'requestId','revision','roundId','game','action','bet','selected','choice'},'BAD_REQUEST')
    p=s.get('pending')
    if action=='start':
        require(not p,'ROUND_ACTIVE')
        bet=req.get('bet')
        require(integer(bet,s['settings']['minBet'],s['settings']['maxBet']),'INVALID_BET')
        require(bet<=s['balance'],'INSUFFICIENT_BALANCE')
        require(s['balance']+bet*4<=MAX_BALANCE,'INVALID_BALANCE')
        d={'selected':req.get('selected')} if g=='car' else {}
        p=build_round({'id':str(uuid.uuid4()),'game':g,'bet':bet,'data':d,
                       'started':when,'balanceBeforeBet':s['balance']},when)
        s['balance']-=bet;s['pending']=p;s['bets'][g]=bet
        events.append(('round:'+p['id'],'stake',-bet))
        return s,events
    rid=req.get('roundId')
    # A previously completed round can be safely synchronized but never processed again.
    if not p or p['id']!=rid or p['game']!=g:
        if any(r['id']==rid and r['game']==g for r in s['history']):return s,events
        require(False,'ROUND_MISMATCH')
    _advance(s,when,events)
    if s['pending'] is None or action=='tick':return s,events
    p=s['pending'];d=p['data'];phase=d['phase'];motion=s['settings']['motion']
    if action=='action':
        require(g in ('tower','chicken') and phase=='ready','ROUND_NOT_READY')
        if g=='tower':
            ms={'off':180,'low':260,'full':460}[motion]
            d.update(phase='drop',plan=tower_plan(d,when,ms))
        else:d.update(phase='cross',plan={'at':when,'ms':650,'safe':chicken_safe_exact(d,when)})
    elif action=='choose':
        require(g=='ocean' and phase=='select' and integer(req.get('choice'),0,4),'ROUND_NOT_READY')
        d.update(phase='reveal',choice=req['choice'],revealAt=when,revealMs={'off':200,'low':450,'full':1050}[motion])
    elif action=='cash':
        if g in ('tower','chicken'):
            require(phase=='ready','ROUND_NOT_READY')
            table=P_TOWER if g=='tower' else P_CHICKEN
            _finish(s,p,table[d['level']], 'Kule tahsilatı' if g=='tower' else 'Yol tahsilatı',
                    {**d,'phase':'ended'},when,events,level=d['level'])
        elif g=='ocean':
            require(phase=='collect','ROUND_NOT_READY')
            _finish(s,p,d['values'][d['choice']],'Hazine bulundu',{**d,'phase':'ended'},when,events,chest=d['choice'])
        elif g=='rocket':
            require(phase=='flight','ROUND_NOT_READY')
            pct=pct_at(d,when)
            # _advance already settled a stop reached at or before server receipt.
            _finish(s,p,pct,'Roket tahsilatı',{**d,'stop':pct,'phase':'ended','crashed':False,'cashAt':when},when,events,stop=d['stop']/100)
        elif g=='car':
            require(phase=='collect' and d['selected']==d['order'][0],'ROUND_NOT_READY')
            _finish(s,p,400,'P1 · '+NAMES[d['order'][0]],{**d,'phase':'ended'},when,events,selected=d['selected'],order=d['order'])
    return s,events
