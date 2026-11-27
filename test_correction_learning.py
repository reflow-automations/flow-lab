from concurrent.futures import Future
import json
import queue
import threading
import time
from types import SimpleNamespace as NS
import pytest
from fastapi.testclient import TestClient
import storage
from app import app
from correction_learning import Repository,candidates,basis_for_placement,own_region,WINDOW_SECONDS,QUIET_SECONDS
from correction_watch import Session,Watcher

def name():
    return storage.save_entry('dictionary',{'value':'Lunaro','aliases':['loenaro']})

def change(before='Ik spreek Lunaaro morgen.',after='Ik spreek Lunaro morgen.'):
    return candidates(before,after,storage.entries('dictionary'))

def test_known_name_learns_alias_and_keeps_manual_rule():
    identifier=name();repo=Repository();items=change()
    assert items and items[0]['mode']=='auto'
    repo.observe('dictation-one',items)
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    assert entry['aliases']==['loenaro','Lunaaro'] and entry['source']=='user'
    case=repo.list()[0];assert case['state']=='learned'
    repo.observe('dictation-one',items)
    assert repo.list()[0]['observations']==1
    from personalization import dictionary_replace
    assert dictionary_replace('Lunaaro komt morgen.')=='Lunaro komt morgen.'

def test_new_name_needs_two_independent_dictations():
    repo=Repository();items=candidates('Ik spreek Alppana morgen.','Ik spreek Alpana morgen.',[])
    assert items[0]['mode']=='repeat'
    repo.observe('one',items);repo.observe('one',items)
    assert repo.list()[0]['state']=='pending'
    repo.observe('two',items)
    assert repo.list()[0]['state']=='learned' and repo.list()[0]['observations']==2

def test_lowercase_name_part_is_learned_with_unchanged_name_context():
    repo=Repository()
    items=candidates('Ik bel Merona pakket morgen.','Ik bel Merona parket morgen.',[])
    assert len(items)==1 and items[0]['wrong']=='Merona pakket' and items[0]['right']=='Merona parket'
    assert items[0]['mode']=='repeat'
    repo.observe('one',items)
    assert repo.list()[0]['state']=='pending'
    repo.observe('two',items)
    assert repo.list()[0]['state']=='learned'
    from personalization import dictionary_replace
    assert dictionary_replace('Een pakket voor Merona pakket.')=='Een pakket voor Merona parket.'

def test_standalone_unknown_name_context_is_visible_as_a_proposal():
    items=candidates('Merona pakket.','Merona parket.',[])
    assert len(items)==1 and items[0]['mode']=='confirm'
    assert items[0]['right']=='Merona parket'

def test_existing_compound_name_learns_only_the_whole_name_alias():
    identifier=storage.save_entry('dictionary',{'value':'Merona Parket','aliases':['merona parket']})
    items=candidates('Ik bel Merona pakket morgen.','Ik bel Merona parket morgen.',storage.entries('dictionary'))
    assert len(items)==1 and items[0]['mode']=='auto' and items[0]['known_id']==identifier
    Repository().observe('one',items)
    from personalization import dictionary_replace
    assert dictionary_replace('Een pakket voor Merona pakket.')=='Een pakket voor Merona Parket.'

@pytest.mark.parametrize(('before','after'),[
    ('Mijn pakket is weg.','Mijn parket is weg.'),
    ('Dit pakket is weg.','Dit parket is weg.'),
    ('Een pakket is weg.','Een parket is weg.'),
    ('Ik bel "Merona pakket".','Ik bel "Merona parket".'),
    ('Ik bel Merona. pakket morgen.','Ik bel Merona. parket morgen.'),
    ('Ik bel Merona niet morgen.','Ik bel Merona wel morgen.'),
])
def test_name_context_does_not_learn_ordinary_words_quotes_or_sentence_boundaries(before,after):
    items=candidates(before,after,[])
    assert all(item['mode']=='hint' and item['wrong']=='pakket' for item in items)
    repo=Repository();repo.observe('one',items);repo.observe('two',items)
    assert not any(row['state']=='learned' for row in repo.list())
    assert not any(row['value']=='Merona parket' for row in storage.entries('dictionary'))

def test_acronym_is_a_proposal_and_can_be_accepted():
    name();repo=Repository();items=change('Ik spreek XYZ morgen.','Ik spreek Lunaro morgen.')
    assert items[0]['mode']=='confirm'
    repo.observe('one',items);repo.observe('two',items)
    case=repo.list()[0];assert case['state']=='pending'
    assert repo.review(case['id'],'accept')['state']=='learned'

@pytest.mark.parametrize(('before','after'),[
 ('Het is morgen klaar.','Het is vrijdag klaar.'),
 ('Het kost 15 euro.','Het kost 50 euro.'),
 ('Het is misschien goed.','Het is zeker goed.'),
 ('Ik spreek Lunaaro morgen.','Een volledig andere tekst met een nieuw verhaal.'),
 ('Ik spreek morgen.','Ik spreek morgen. Lunaro komt ook.'),
 ('Ik gebruik "Lunaaro" hier.','Ik gebruik "Lunaro" hier.'),
 ('Ik gebruik `Lunaaro` hier.','Ik gebruik `Lunaro` hier.'),
 ('Mail Lunaaro@example.test.','Mail Lunaro@example.test.'),
 ('Open /tmp/Lunaaro.txt.','Open /tmp/Lunaro.txt.'),
 ('Gebruik config.Lunaaro.','Gebruik config.Lunaro.'),
 ('Gebruik sk-privatekey.','Gebruik sk-otherprivatekey.'),
 ('Gebruik AABBCCDDEEFFAABB.','Gebruik AABBCCDDEEFFAABC.'),
 ('Wis deze woorden.',''),
])
def test_non_word_corrections_and_protected_content_are_not_learned(before,after):
    name();assert candidates(before,after,storage.entries('dictionary'))==[]

def test_undo_removes_only_own_alias_and_preserves_later_manual_aliases():
    identifier=name();repo=Repository();repo.observe('one',change());case=repo.list()[0]
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    storage.save_entry('dictionary',{**entry,'aliases':entry['aliases']+['handmatige variant']})
    assert repo.review(case['id'],'undo')['state']=='undone'
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    assert entry['aliases']==['loenaro','handmatige variant']
    repo.observe('two',change())
    assert 'Lunaaro' not in next(row for row in storage.entries('dictionary') if row['id']==identifier)['aliases']

def test_editing_back_within_same_dictation_retracts_automatic_alias():
    identifier=name();repo=Repository();repo.observe('one',change());repo.observe('one',[])
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    assert entry['aliases']==['loenaro'] and repo.list()[0]['state']=='withdrawn'

def test_automatic_retraction_does_not_overwrite_manual_changes():
    identifier=name();repo=Repository();repo.observe('one',change())
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    storage.save_entry('dictionary',{**entry,'aliases':entry['aliases']+['manual']})
    repo.observe('one',[])
    assert repo.list()[0]['state']=='conflict'
    assert next(row for row in storage.entries('dictionary') if row['id']==identifier)['aliases']==['loenaro','Lunaaro','manual']

def test_disabled_deleted_and_removed_aliases_are_not_silently_restored():
    identifier=name();repo=Repository();items=change()
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    storage.save_entry('dictionary',{**entry,'enabled':False})
    assert change()==[];repo.observe('one',items)
    assert repo.list()==[]
    storage.save_entry('dictionary',{**entry,'enabled':True})
    repo.observe('two',items)
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    storage.save_entry('dictionary',{**entry,'aliases':['loenaro']})
    repo.observe('three',items)
    assert next(row for row in storage.entries('dictionary') if row['id']==identifier)['aliases']==['loenaro']
    storage.delete_entry('dictionary',identifier);repo.observe('four',items)
    assert not any(row['value']=='Lunaro' for row in storage.entries('dictionary'))

def test_existing_alias_conflict_keeps_both_manual_rules():
    name();storage.save_entry('dictionary',{'value':'DifferentName','aliases':['Lunaaro']})
    repo=Repository();repo.observe('one',change())
    assert repo.list()[0]['state']=='conflict'
    assert next(row for row in storage.entries('dictionary') if row['value']=='DifferentName')['aliases']==['Lunaaro']

def test_field_basis_owns_only_inserted_text_and_rejects_uncertain_fields():
    basis=basis_for_placement('Prefix Lunaaro einde','Lunaaro','Prefix ',' einde')
    assert own_region(basis,'Prefix Lunaro einde')=='Lunaro'
    assert own_region(basis,'Ander prefix Lunaro einde') is None
    assert basis_for_placement('Wrong','Expected','','') is None
    assert basis_for_placement('Lunaaro','Lunaaro','Fake placeholder','')['prefix']==''

def test_quiet_period_timeout_and_composition():
    basis={'original':'Ik spreek Lunaaro.','prefix':'','suffix':''};session=Session(basis,0)
    assert session.sample({'text':'Ik spreek Luna'},.5)[0]=='wait'
    assert session.sample({'text':'Ik spreek Lunaro.','composing':True},1)[0]=='wait'
    assert session.sample({'text':'Ik spreek Lunaro.'},2)[0]=='wait'
    assert session.sample({'text':'Ik spreek Lunaro.'},2.6)==('stable','Ik spreek Lunaro.')
    assert session.sample({'text':'Ik spreek Lunaro.'},3)[0]=='wait'
    assert session.sample({'text':'anything'},WINDOW_SECONDS)[0]=='stop'
    assert Session(basis,0).sample(None,.5)[0]=='stop'

def test_turned_off_learning_creates_no_worker_or_observation():
    calls=[];watch=Watcher(lambda:calls.append('worker'),lambda *_:None,NS(),lambda:False,lambda *_:None)
    watch.begin(1,(1,),{'original':'x','prefix':'','suffix':''},'one')
    assert calls==[]

def test_one_slow_read_ends_only_that_session_and_repeated_timeouts_pause_temporarily():
    import correction_watch as module
    calls=[];reports=queue.Queue()
    class Pending:
        def result(self,timeout):raise TimeoutError()
        def cancel(self):calls.append('cancel')
    factory=lambda:calls.append('worker') or NS(submit=lambda *_:Pending())
    watch=Watcher(factory,lambda *_:None,NS(),lambda:True,lambda status:calls.append(status),reports.put)
    basis={'original':'x','prefix':'','suffix':''}
    for number in range(module.TIMEOUT_LIMIT):
        assert not watch.stalled
        watch.begin(1,(1,),basis,f'd{number}')
        assert reports.get(timeout=2)['end']=='read_timeout'
    # Every hung worker is replaced, the third timeout in a row pauses learning.
    assert watch.stalled and calls.count('worker')==module.TIMEOUT_LIMIT and calls.count('stalled')==1
    watch.begin(1,(1,),basis,'paused')
    assert reports.get(timeout=2)['outcome']=='paused' and calls.count('worker')==module.TIMEOUT_LIMIT
    watch.paused_until=0
    assert not watch.stalled
    watch.begin(1,(1,),basis,'resumed')
    assert reports.get(timeout=2)['end']=='read_timeout' and calls.count('worker')==module.TIMEOUT_LIMIT+1


def test_a_successful_read_resets_the_timeout_count(monkeypatch):
    import correction_watch as module
    monkeypatch.setattr(module,'POLL_SECONDS',.01)
    reports=queue.Queue();results=iter([TimeoutError(),TimeoutError(),{'text':'x'},TimeoutError()])
    class Read:
        def __init__(self):self.value=next(results)
        def result(self,timeout):
            if isinstance(self.value,Exception):raise self.value
            return self.value
        def cancel(self):pass
    watch=Watcher(lambda:NS(submit=lambda *_:Read()),lambda *_:None,NS(),lambda:True,lambda *_:None,reports.put)
    for number in range(3):
        watch.begin(1,(1,),{'original':'x','prefix':'','suffix':''},f'd{number}');reports.get(timeout=2)
    assert watch.timeouts==1 and not watch.stalled


def test_whitespace_only_differences_still_give_a_learning_basis():
    dictated='Ik spreek Lunaaro.\n\nTot morgen.'
    basis=basis_for_placement('Ik spreek Lunaaro.\nTot morgen. ',dictated,'','')
    assert basis and basis['squash'] and basis['original']=='Ik spreek Lunaaro.\nTot morgen.'
    assert own_region(basis,'Ik spreek Lunaro.\n\n  Tot morgen.')=='Ik spreek Lunaro.\nTot morgen.'
    assert basis_for_placement('Ik spreek iets anders.\nTot morgen.',dictated,'','') is None
    prefix=basis_for_placement('Hoi, Ik spreek Lunaaro.\nTot morgen.',dictated,'Hoi, ','')
    assert prefix['prefix']=='Hoi, ' and own_region(prefix,'Hoi, Ik spreek Lunaro.\nTot morgen.')=='Ik spreek Lunaro.\nTot morgen.'


def test_session_final_needs_a_short_steady_edit():
    import correction_watch as module
    basis={'original':'Ik spreek Lunaaro.','prefix':'','suffix':''}
    session=Session(basis,0)
    session.sample({'text':'Ik spreek Luna.'},.2)
    assert session.sample({'text':''},.3)==('stop','field_cleared') and session.final() is None
    session=Session(basis,0)
    session.sample({'text':'Ik spreek Lunaro.'},.2);session.sample({'text':'Ik spreek Lunaro.'},.2+module.SEND_QUIET_SECONDS)
    assert session.final()=='Ik spreek Lunaro.'
    session=Session(basis,0)
    assert session.sample({'text':'Ik spreek Lunaro.'},.2)[0]=='wait' and session.sample({'text':'Ik spreek Lunaro.'},2)[0]=='stable'
    assert session.final() is None # already evaluated


def run_watch(monkeypatch,texts,basis=None,catalog_name=False):
    """Feed fictional field reads in order; the last read repeats."""
    import correction_watch as module
    monkeypatch.setattr(module,'POLL_SECONDS',.01);monkeypatch.setattr(module,'SEND_QUIET_SECONDS',.03)
    if catalog_name:name()
    texts=list(texts);notices=queue.Queue();reports=queue.Queue()
    def submit(fn,*args):
        future=Future();value=texts.pop(0) if len(texts)>1 else texts[0]
        future.set_result(None if value is None else {'text':value});return future
    repo=Repository();watch=Watcher(lambda:NS(submit=submit),lambda *_:None,repo,lambda:True,notices.put,reports.put)
    watch.begin(10,(2,),basis or {'original':'Ik spreek Lunaaro morgen.','prefix':'','suffix':''},'one')
    report=reports.get(timeout=6)
    proposals=[]
    while not notices.empty():
        notice=notices.get()
        if isinstance(notice,dict) and notice['kind']=='proposal':proposals.append(notice['proposal'])
    return watch,repo,report,proposals


def test_correcting_and_sending_quickly_still_offers_the_last_edit(monkeypatch):
    texts=['Ik spreek Lunaaro morgen.']+['Ik spreek Alpana morgen.']*6+['']
    watch,repo,report,proposals=run_watch(monkeypatch,texts)
    assert report['end']=='field_cleared' and report['final'] and report['proposed']==1
    case=repo.list()[0];assert case['state']=='pending' and case['right']=='Alpana'
    proposal=proposals[-1];assert proposal['detached'] and proposal['final'] and watch.is_current(proposal)
    assert watch.request_review(proposal,'accept')
    deadline=time.monotonic()+2
    while time.monotonic()<deadline and repo.list()[0]['state']!='learned':time.sleep(.01)
    assert repo.list()[0]['state']=='learned'


def test_known_name_learned_before_sending_shows_an_undo_card(monkeypatch):
    texts=['Ik spreek Lunaaro morgen.']+['Ik spreek Lunaro morgen.']*6+['']
    watch,repo,report,proposals=run_watch(monkeypatch,texts,catalog_name=True)
    assert report['learned']==1 and repo.list()[0]['state']=='learned'
    card=proposals[-1];assert card['state']=='learned' and card['detached']
    assert watch.request_review(card,'undo')
    deadline=time.monotonic()+2
    while time.monotonic()<deadline and repo.list()[0]['state']!='undone':time.sleep(.01)
    assert repo.list()[0]['state']=='undone'
    from personalization import dictionary_replace
    assert dictionary_replace('Lunaaro komt.')=='Lunaaro komt.'


def test_half_typed_word_before_sending_is_not_proposed(monkeypatch):
    watch,repo,report,proposals=run_watch(monkeypatch,['Ik spreek Lunaaro morgen.','Ik spreek Alp morgen.',''])
    assert report['end']=='field_cleared' and not report['final'] and repo.list()==[] and proposals==[]


def test_late_basis_comes_from_the_first_own_read(monkeypatch):
    spec={'pending':True,'dictated':'Ik spreek Lunaaro morgen.','prefix':'','suffix':''}
    texts=['','Ik spreek Lunaaro morgen.']+['Ik spreek Alpana morgen.']*6+['']
    watch,repo,report,proposals=run_watch(monkeypatch,texts,basis=spec)
    assert report['basis']=='late' and repo.list()[0]['right']=='Alpana'
    watch,repo,report,proposals=run_watch(monkeypatch,['Totaal iets anders.'],basis=spec)
    assert report['end']=='no_basis'


def test_learning_report_never_contains_text(monkeypatch,tmp_path):
    from insertion_log import write_learning,prune_reports
    watch,repo,report,proposals=run_watch(monkeypatch,['Ik spreek Lunaaro morgen.']+['Ik spreek Alpana morgen.']*6+[''])
    write_learning(tmp_path,{**report,'text':'Ik spreek Alpana morgen.'})
    line=(tmp_path/'desktop-learning.jsonl').read_text(encoding='utf-8')
    assert 'Alpana' not in line and 'Lunaaro' not in line and json.loads(line)['end']=='field_cleared'
    prune_reports(tmp_path,force=True)
    assert json.loads((tmp_path/'desktop-learning.jsonl').read_text(encoding='utf-8'))['recording_id']=='one'


def test_one_removed_word_elsewhere_no_longer_cancels_a_correction():
    name();reasons=[]
    items=candidates('Ik spreek eigenlijk Lunaaro morgen.','Ik spreek Lunaro morgen.',storage.entries('dictionary'),reasons)
    assert [(i['wrong'],i['right']) for i in items]==[('Lunaaro','Lunaro')]
    items=candidates('Ik spreek de Lunaaro morgen.','Ik spreek Lunaro morgen.',storage.entries('dictionary'))
    assert [(i['wrong'],i['right'],i['mode']) for i in items]==[('Lunaaro','Lunaro','auto')]
    items=candidates('Uh ik spreek Lunaaro morgen graag.','Ik spreek Lunaro morgen.',storage.entries('dictionary'),reasons)
    assert [(i['wrong'],i['right']) for i in items]==[('Lunaaro','Lunaro')] and 'words_added_or_removed' in reasons


def test_skipped_corrections_leave_a_reason_code():
    reasons=[];assert candidates('Het is morgen klaar.','Het is vrijdag klaar.',[],reasons)==[] and reasons==['common_word']
    reasons=[];assert candidates('Het model A3B draait.','Het model A4B draait.',[],reasons)==[] and reasons==['digits']
    reasons=[];candidates('Ik zie kat.','Ik zie hond.',[],reasons);assert reasons==['short_or_unrelated_word']


def test_lowercase_spelling_with_moderate_distance_becomes_a_hint():
    items=candidates('De meel is verstuurd.','De mail is verstuurd.',[])
    assert len(items)==1 and items[0]['mode']=='hint'
    assert candidates('De tafel is klaar.','De agenda is klaar.',[])==[]

def test_learning_api_respects_origin_and_accept_ignore_undo():
    name();repo=Repository();repo.observe('one',change('Ik spreek XYZ.','Ik spreek Lunaro.'))
    identifier=repo.list()[0]['id'];client=TestClient(app)
    path='/api/learning/'+identifier
    assert client.post(path+'/accept',headers={'Origin':'https://example.com'}).status_code==403
    origin={'Origin':'http://127.0.0.1:17865'}
    assert client.post(path+'/accept',headers=origin).json()['item']['state']=='learned'
    assert client.post(path+'/undo',headers=origin).json()['item']['state']=='undone'
    assert client.post(path+'/ignore',headers=origin).json()['item']['state']=='ignored'

def test_manual_canonical_rename_between_detection_and_commit_wins():
    identifier=name();items=change();entry=storage.entries('dictionary')[0]
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    storage.save_entry('dictionary',{**entry,'value':'Lunara'})
    repo=Repository();repo.observe('one',items)
    assert repo.list()[0]['state']=='conflict'
    assert not any(row['value']=='Lunaro' for row in storage.entries('dictionary'))

def test_correcting_final_known_name_then_continuing_to_type():
    name()
    items=change('Ik spreek Lunaaro.','Ik spreek Lunaro. Dat wilde ik nog toevoegen.')
    assert len(items)==1 and items[0]['wrong']=='Lunaaro' and items[0]['right']=='Lunaro'

def test_two_aliases_can_be_undone_independently():
    identifier=name();repo=Repository()
    repo.observe('one',change())
    repo.observe('two',change('Ik spreek Lunnaro morgen.','Ik spreek Lunaro morgen.'))
    cases=repo.list();assert len(cases)==2 and all(row['state']=='learned' for row in cases)
    first=next(row for row in cases if row['wrong']=='Lunaaro')
    repo.review(first['id'],'undo')
    entry=next(row for row in storage.entries('dictionary') if row['id']==identifier)
    assert entry['aliases']==['loenaro','Lunnaro']

def test_learning_snapshot_checks_same_field_password_and_composition(monkeypatch):
    import desktop_windows as w
    element=NS(GetRuntimeId=lambda:(1,2),CurrentIsPassword=False,CurrentIsEnabled=True)
    uia=NS(GetFocusedElement=lambda:element);reads=[]
    monkeypatch.setattr(w,'foreground',lambda:10)
    monkeypatch.setattr(w,'field_text',lambda *_:reads.append(1) or 'Ik spreek Lunaro.')
    monkeypatch.setattr(w,'pattern',lambda *args:None)
    assert w.learning_snapshot(uia,None,10,(1,2))=={'text':'Ik spreek Lunaro.','composing':False}
    reads.clear();assert w.learning_snapshot(uia,None,10,(9,9)) is None and not reads
    element.CurrentIsPassword=True
    assert w.learning_snapshot(uia,None,10,(1,2)) is None and not reads
    element.CurrentIsPassword=False
    monkeypatch.setattr(w,'pattern',lambda *args:NS(GetActiveComposition=lambda:NS(GetText=lambda _: 'x')) if args[2]=='UIA_TextEditPatternId' else None)
    assert w.learning_snapshot(uia,None,10,(1,2))['composing']

def test_stopping_watcher_cancels_pending_observation():
    future=Future();submitted=threading.Event();calls=[]
    worker=NS(submit=lambda *_:submitted.set() or future)
    watch=Watcher(lambda:worker,lambda *_:None,NS(catalog=lambda:calls.append('catalog')),lambda:True,lambda *_:None)
    watch.begin(1,(1,),{'original':'Lunaaro','prefix':'','suffix':''},'one')
    assert submitted.wait(.2)
    watch.stop();future.set_result({'text':'Lunaro'})
    time.sleep(.02)
    assert calls==[]


def test_lowercase_correction_requires_confirmation_and_never_replaces_source():
    from personalization import dictionary_replace,spelling_hint_prompt
    repo=Repository();before='De testcache is gerekt.';after='De testcache is gereset.'
    items=candidates(before,after,repo.catalog())
    assert len(items)==1 and items[0]['mode']=='hint'
    repo.observe('one',items);repo.observe('two',items)
    case=repo.list()[0];assert case['state']=='pending'
    assert 'gereset' not in spelling_hint_prompt()
    repo.review(case['id'],'accept')
    entry=next(e for e in storage.entries('dictionary') if e['source']=='spelling-hint')
    assert entry['value']=='gereset' and entry['aliases']==['gereset']
    assert dictionary_replace('Dit papier is gerekt.')=='Dit papier is gerekt.'
    assert 'gereset' in spelling_hint_prompt()
    # A later stable revision of the SAME correction must not retract its own hint.
    repo.observe('two',candidates(before,after+' Morgen testen.',repo.catalog()))
    assert repo.list()[0]['state']=='learned' and 'gereset' in spelling_hint_prompt()
    repo.review(case['id'],'undo')
    assert 'gereset' not in spelling_hint_prompt()


def test_hint_revision_invalidates_old_receipt_without_a_replacement_chain():
    repo=Repository();before='De testcache is gerekt.'
    repo.observe('one',candidates(before,'De testcache is geresit.',[]))
    old=repo.list()[0]
    repo.observe('one',candidates(before,'De testcache is gereset.',[]))
    with pytest.raises(ValueError):repo.review(old['id'],'accept',expected_revision=old['updated_at'],dictation_id='one')
    new=next(r for r in repo.list() if r['right']=='gereset')
    assert new['wrong']=='gerekt' and new['state']=='pending'
    repo.review(new['id'],'accept',expected_revision=new['updated_at'],dictation_id='one')
    assert [e['value'] for e in storage.entries('dictionary') if e['source']=='spelling-hint']==['gereset']
    repo.observe('one',[])
    assert not any(e['source']=='spelling-hint' for e in storage.entries('dictionary'))


def test_ignored_hint_and_manual_edits_are_respected():
    repo=Repository();items=candidates('De testcache is gerekt.','De testcache is gereset.',[])
    repo.observe('one',items);case=repo.list()[0];repo.review(case['id'],'ignore')
    repo.observe('two',items);assert repo.list()[0]['state']=='ignored'
    assert not any(e['source']=='spelling-hint' for e in storage.entries('dictionary'))
    repo.review(case['id'],'accept')
    entry=next(e for e in storage.entries('dictionary') if e['source']=='spelling-hint')
    storage.save_entry('dictionary',{**entry,'value':'geresetted','aliases':['geresetted']})
    changed=next(e for e in storage.entries('dictionary') if e['id']==entry['id'])
    assert changed['source']=='spelling-hint'
    repo.observe('one',[])
    assert repo.list()[0]['state']=='conflict'
    assert next(e for e in storage.entries('dictionary') if e['id']==entry['id'])['value']=='geresetted'


def test_popup_review_transaction_rolls_back_if_session_stops():
    repo=Repository();repo.observe('one',candidates('De testcache is gerekt.','De testcache is gereset.',[]))
    case=repo.list()[0];checks=iter([True,False])
    with pytest.raises(ValueError):repo.review(case['id'],'accept',expected_revision=case['updated_at'],dictation_id='one',active=lambda:next(checks))
    assert repo.list()[0]['state']=='pending'
    assert not any(e['source']=='spelling-hint' for e in storage.entries('dictionary'))


def watch_fixture(monkeypatch):
    import correction_watch as module
    monkeypatch.setattr(module,'POLL_SECONDS',.01);monkeypatch.setattr(module,'QUIET_SECONDS',.02)
    state={'text':'De testcache is gerekt.'};notices=queue.Queue()
    def submit(fn,*args):
        future=Future();future.set_result({'text':state['text']} if state['text'] is not None else None);return future
    repo=Repository();watch=Watcher(lambda:NS(submit=submit),lambda *_:None,repo,lambda:True,notices.put)
    watch.begin(10,(2,),{'original':state['text'],'prefix':'','suffix':''},'one')
    state['text']='De testcache is gereset.'
    deadline=time.monotonic()+2
    while time.monotonic()<deadline:
        notice=notices.get(timeout=2)
        if isinstance(notice,dict) and notice['kind']=='proposal':return watch,repo,state,notice['proposal']
    raise AssertionError('No proposal')


def test_watcher_confirms_only_a_fresh_read_of_the_same_stable_edit(monkeypatch):
    watch,repo,state,proposal=watch_fixture(monkeypatch)
    try:
        assert watch.request_review(proposal,'accept')
        deadline=time.monotonic()+2
        while time.monotonic()<deadline and repo.list()[0]['state']!='learned':time.sleep(.01)
        assert repo.list()[0]['state']=='learned' and watch.proposal is None
    finally:watch.stop()


@pytest.mark.parametrize('replacement',[None,'De testcache is geresit.','De testcache is gerekt.'])
def test_watcher_rejects_click_after_field_loss_edit_or_undo(monkeypatch,replacement):
    watch,repo,state,proposal=watch_fixture(monkeypatch)
    try:
        state['text']=replacement
        assert watch.request_review(proposal,'accept')
        deadline=time.monotonic()+2
        while time.monotonic()<deadline and watch.proposal is proposal:time.sleep(.01)
        assert not any(e['source']=='spelling-hint' for e in storage.entries('dictionary'))
        assert not watch.request_review(proposal,'accept')
    finally:watch.stop()


def test_expired_popup_keeps_pending_case_without_learning(monkeypatch):
    watch,repo,state,proposal=watch_fixture(monkeypatch)
    try:
        proposal['expires_at']=time.monotonic()-1
        assert not watch.request_review(proposal,'accept')
        deadline=time.monotonic()+1
        while time.monotonic()<deadline and watch.proposal is proposal:time.sleep(.01)
        assert repo.list()[0]['state']=='pending'
        assert not any(e['source']=='spelling-hint' for e in storage.entries('dictionary'))
    finally:watch.stop()
