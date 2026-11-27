"""Bounded read-only sampling of the last dictation, isolated from insertion UIA."""
import threading
import time
from correction_learning import WINDOW_SECONDS,QUIET_SECONDS,own_region,candidates,basis_for_placement
POLL_SECONDS=.2
SEND_QUIET_SECONDS=.4   # last edit before the field was sent or left: proposal only via a click
FIRST_READ_SECONDS=1.5  # includes starting a fresh UIA worker
READ_SECONDS=.8
BASIS_SECONDS=3         # rich editors can expose the pasted text a moment later
TIMEOUT_LIMIT=3         # consecutive slow reads before learning pauses
PAUSE_SECONDS=300
CARD_SECONDS=10

class Session:
    def __init__(self,basis,started):
        self.basis=basis;self.started=started;self.last_value=basis['original']
        self.changed_at=started;self.seen_at=started;self.delivered=None;self.edits=0

    def sample(self,snapshot,now):
        if now-self.started>=WINDOW_SECONDS:return 'stop','window_expired'
        if not snapshot:return 'stop','field_unreadable'
        region=own_region(self.basis,snapshot['text'])
        if region is None:return 'stop','field_changed'
        if not region.strip():return 'stop','field_cleared'
        if snapshot.get('composing'):
            self.changed_at=self.seen_at=now;self.last_value=region;return 'wait',None
        if region!=self.last_value:
            self.last_value=region;self.changed_at=self.seen_at=now;self.edits+=1;return 'wait',None
        self.seen_at=now
        if now-self.changed_at<QUIET_SECONDS or region==self.delivered:return 'wait',None
        self.delivered=region
        return 'stable',region

    def final(self):
        """Last edit seen before the field was sent, cleared or left."""
        if self.last_value in (self.basis['original'],self.delivered):return None
        if self.seen_at-self.changed_at<SEND_QUIET_SECONDS:return None
        return self.last_value

class Watcher:
    def __init__(self,worker_factory,snapshot,repository,enabled,notify,report=lambda _:None):
        self.worker_factory=worker_factory;self.snapshot=snapshot;self.repository=repository
        self.enabled=enabled;self.notify=notify;self.report=report;self.worker=None;self.token=None
        self.timeouts=0;self.paused_until=0.
        self.proposal=None;self.review_request=None

    @property
    def stalled(self):
        return time.monotonic()<self.paused_until

    def is_current(self,proposal):
        if not proposal or self.proposal is not proposal or not self.enabled() or time.monotonic()>=proposal['expires_at']:return False
        # A detached card needs no fresh field read: undo is always safe, and a
        # final proposal is still checked against its case revision and evidence.
        return proposal.get('detached') or (self.token is proposal['token'] and not proposal['token'].is_set())

    def clear_proposal(self):
        old=self.proposal;self.proposal=None;self.review_request=None
        if old:self.notify({'kind':'proposal_clear','proposal':old})

    def request_review(self,proposal,action):
        if not self.is_current(proposal) or self.review_request:return False
        if proposal.get('detached'):
            if action not in ('accept','ignore','undo','dismiss'):return False
            self.proposal=None
            if action!='dismiss':threading.Thread(target=self._review_detached,args=(proposal,action),daemon=True).start()
            return True
        if action not in ('accept','ignore'):return False
        self.review_request=(proposal,action)
        return True

    def _review_detached(self,proposal,action):
        try:
            if proposal['state']=='learned':
                if action=='undo':self.repository.review(proposal['case_id'],'undo')
            else:
                self.repository.review(proposal['case_id'],action,expected_revision=proposal['revision'],
                                       dictation_id=proposal['dictation_id'],active=self.enabled)
            self.notify('changed')
        except ValueError:pass # A later revision or user decision wins.

    def stop(self):
        if self.token:self.token.set()
        self.token=None
        self.clear_proposal()

    def begin(self,hwnd,runtime,basis,dictation_id):
        self.stop()
        if not self.enabled():return
        if not basis or not dictation_id:
            self.report({'recording_id':dictation_id,'outcome':'no_basis'});return
        if self.stalled:
            self.report({'recording_id':dictation_id,'outcome':'paused'});return
        fresh=self.worker is None
        if fresh:self.worker=self.worker_factory()
        worker=self.worker
        token=threading.Event();self.token=token
        def active():return not token.is_set() and self.enabled()
        def run():
            started=time.monotonic()
            info={'recording_id':dictation_id,'outcome':'started','basis':'pending' if basis.get('pending') else 'squash' if basis.get('squash') else 'exact',
                  'reads':0,'read_ms_max':0,'edits':0,'evaluations':0,'candidates':0,'learned':0,'proposed':0,'filtered':{},'final':False}
            session=None if basis.get('pending') else Session(basis,started)
            end='stopped';first=fresh
            while active():
                if time.monotonic()-started>=WINDOW_SECONDS:end='window_expired';break
                future=None
                try:
                    future=worker.submit(self.snapshot,hwnd,runtime)
                    asked=time.monotonic()
                    snapshot=future.result(timeout=FIRST_READ_SECONDS if first else READ_SECONDS)
                    first=False;self.timeouts=0;info['reads']+=1
                    info['read_ms_max']=max(info['read_ms_max'],round((time.monotonic()-asked)*1000))
                    if not active():break
                    if session is None:
                        # The placement read was empty or stale; take the basis from our own first read.
                        resolved=snapshot and basis_for_placement(snapshot['text'],basis['dictated'],basis['prefix'],basis['suffix'])
                        if resolved:
                            session=Session(resolved,time.monotonic());info['basis']='late_squash' if resolved.get('squash') else 'late'
                        elif not snapshot or time.monotonic()-started>=BASIS_SECONDS:
                            end='no_basis';break
                        token.wait(POLL_SECONDS);continue
                    current=own_region(session.basis,snapshot['text']) if snapshot else None
                    if (self.proposal and not self.proposal.get('detached')
                            and (current!=self.proposal['region'] or snapshot.get('composing') or not self.is_current(self.proposal))):
                        self.clear_proposal()
                    state,region=session.sample(snapshot,time.monotonic())
                    if state=='stop':end=region;break
                    requested=self.review_request;self.review_request=None
                    if requested:
                        proposal,action=requested
                        if (self.is_current(proposal) and current==proposal['region'] and not snapshot.get('composing')
                                and time.monotonic()-session.changed_at>=QUIET_SECONDS):
                            try:
                                self.repository.review(proposal['case_id'],action,expected_revision=proposal['revision'],
                                                       dictation_id=dictation_id,active=lambda:active() and self.is_current(proposal))
                                self.notify('changed')
                            except ValueError:pass # A later revision or user decision wins.
                        self.clear_proposal()
                    if state=='stable':
                        self._evaluate(session,region,dictation_id,hwnd,runtime,token,info,active,final=False)
                except TimeoutError:
                    if future:future.cancel()
                    # The hung provider keeps its own thread; the next dictation gets a fresh worker.
                    if self.worker is worker:self.worker=None
                    self.timeouts+=1;end='read_timeout'
                    if self.timeouts>=TIMEOUT_LIMIT:
                        self.paused_until=time.monotonic()+PAUSE_SECONDS;self.timeouts=0
                        if self.enabled():self.notify('stalled')
                    break
                except Exception:
                    end='read_error';break # Incompatible provider: learning stops without touching the text.
                token.wait(POLL_SECONDS)
            ended_itself=self.token is token
            token.set()
            if ended_itself and self.proposal and not self.proposal.get('detached'):self.clear_proposal()
            if session:
                info['edits']=session.edits
                region=session.final() if ended_itself and end!='stopped' else None
                if region is not None:
                    info['final']=True
                    self._evaluate(session,region,dictation_id,hwnd,runtime,token,info,
                                   lambda:self.enabled() and self.token is token,final=True)
            info['end']=end;info['duration_ms']=round((time.monotonic()-started)*1000)
            self.report(info)
        threading.Thread(target=run,daemon=True).start()

    def _evaluate(self,session,region,dictation_id,hwnd,runtime,token,info,active,final):
        reasons=[]
        items=candidates(session.basis['original'],region,self.repository.catalog(),reasons)
        info['evaluations']+=1;info['candidates']+=len(items)
        for reason in reasons:info['filtered'][reason]=info['filtered'].get(reason,0)+1
        changes=self.repository.observe(dictation_id,items,active=active)
        if not changes or not active():return
        self.notify('changed')
        rows=[row for row in self.repository.list() if row['id'] in changes]
        info['learned']+=sum(row['state']=='learned' for row in rows)
        info['proposed']+=sum(row['state']=='pending' for row in rows)
        row=next((row for row in rows if row['state']=='pending'),None) or next((row for row in rows if row['state']=='learned'),None)
        if not row:return
        self.clear_proposal()
        now=time.monotonic()
        proposal={'case_id':row['id'],'revision':row['updated_at'],'dictation_id':dictation_id,
                  'hwnd':hwnd,'runtime':runtime,'token':token,'region':region,'wrong':row['wrong'],
                  'right':row['right'],'mode':row['mode'],'state':row['state'],
                  'detached':final or row['state']=='learned','final':final,
                  'expires_at':now+CARD_SECONDS if final else min(session.started+WINDOW_SECONDS,now+CARD_SECONDS)}
        self.proposal=proposal
        self.notify({'kind':'proposal','proposal':proposal})
