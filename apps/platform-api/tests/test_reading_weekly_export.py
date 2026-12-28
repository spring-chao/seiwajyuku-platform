"""Exercise the production export against the same isolated SQLite/MySQL fixtures."""
import io
import json
from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.api.auth import current_user
from app.db import execute, fetch_one, transaction
from app.main import app
from app.services import credit_source_imports as sources
from app.services import learning_credits as credits
from app.services import learning_activity_credits as activity
from app.services import reading_weekly_export as weekly
from app.services import reading_monthly_export as monthly
from test_credit_source_excel import source_fixture
from test_learning_activity_credits import _calendar


@pytest.fixture
def reading_fixture(source_fixture):
    f=source_fixture
    _calendar(f, year=2026, day_types={**{f'2026-10-{d:02}':'NORMAL_WORKDAY' for d in range(5,10)},
        '2026-10-10':'ADJUSTED_WORKDAY','2026-10-11':'WEEKEND'}, label='weekly-'+f['suffix'])
    with transaction() as c:
        now=credits._db_timestamp(c); gid='weekly-group-'+f['suffix']
        execute(c,"INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) VALUES (?,?,'第一组','GROUP',?,1,?,?)",(gid,gid,f['class_id'],now,now))
        execute(c,"INSERT INTO member_org_relations(member_id,org_unit_id,relation_type,is_primary,valid_from,created_at,updated_at) VALUES (?,?,'STUDY_GROUP',1,'2020-01-01',?,?)",(f['member_id'],gid,now,now))
        mid=int(execute(c,"INSERT INTO members(member_code,name,org_unit_id,status,created_at,updated_at) VALUES (?,'临时暂停学员',?,'ACTIVE',?,?)",('weekly-'+f['suffix'],f['class_id'],now,now)).lastrowid)
        for oid,kind in [(f['class_id'],'STUDY_CLASS'),(gid,'STUDY_GROUP')]:
            execute(c,"INSERT INTO member_org_relations(member_id,org_unit_id,relation_type,is_primary,valid_from,created_at,updated_at) VALUES (?,?,?,1,'2020-01-01',?,?)",(mid,oid,kind,now,now))
        f.update(paused_id=mid,group_id=gid)
    return f


def save(f, days, label='weekly.xlsx'):
    book=Workbook(); sheet=book.active; sheet.title='读书打卡'; sheet.append(sources.HEADERS['DAILY_READING'])
    for day,state in days: sheet.append([f['member_code'],f['name'],day,state])
    data=io.BytesIO(); book.save(data)
    p=sources.preview(data.getvalue(),'DAILY_READING',f['class_id'],'{}','',f['actor'])
    assert p['error_count']==0
    return sources.register(data.getvalue(),'DAILY_READING',f['class_id'],'{}','',label,p['fingerprint'],f['actor'])['id']


def export(f, pauses=(), start='2026-10-05', end='2026-10-09'):
    return load_workbook(io.BytesIO(weekly.export_weekly(f['actor'],f['class_id'],start,end,pauses)))


def pause(mid, start='2026-10-05', end='2026-10-09'):
    return {'member_id':mid,'occurred_from':start,'occurred_to':end,'reason':'TEMPORARY'}


@pytest.mark.parametrize('name', ['吴越一班精进组', '观摩组', '吴越一班观摩组'])
def test_exempt_group_is_last_in_workbook_and_excluded_from_rates(reading_fixture, name):
    f=reading_fixture
    with transaction() as c:
        now=credits._db_timestamp(c); gid='exempt-last-'+f['suffix']
        execute(c,"INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) VALUES (?,?,?,'GROUP',?,1,?,?)",(gid,gid,name,f['class_id'],now,now))
        execute(c,"UPDATE member_org_relations SET org_unit_id=? WHERE member_id=? AND relation_type='STUDY_GROUP'",(gid,f['paused_id']))
        roster=weekly._roster(c,{f['class_id']},date(2026,10,5),date(2026,10,9))
    assert [r['group_name'] for r in roster]==['第一组',name]
    save(f,[('2026-10-05','是')])
    ws=export(f).active
    people=[r for r in ws.iter_rows() if r[1].value in (f['name'],'临时暂停学员')]
    assert [r[1].value for r in people]==[f['name'],'临时暂停学员']
    assert people[-1][2].value=='免要求'
    assert people[-1][7].value is None
    summary=next(r for r in ws.iter_rows() if r[0].value=='汇总')
    assert [cell.value for cell in summary[7:9]] == [1, 0.2]


def test_partial_and_full_temporary_pause_exclude_person_days_and_keep_original_facts(reading_fixture):
    f=reading_fixture; save(f, [('2026-10-05','是'),('2026-10-06','是'),('2026-10-07','否')])
    original=fetch_one('SELECT status FROM members WHERE id=?',(f['paused_id'],))
    book=export(f,[pause(f['member_id'],'2026-10-07'),pause(f['paused_id'])]); ws=book.active
    member=next(r for r in ws.iter_rows() if r[1].value==f['name']); full=next(r for r in ws.iter_rows() if r[1].value=='临时暂停学员')
    assert [v.value for v in member[2:7]]==['√','√','暂停','暂停','暂停']
    assert member[7].value==1 and full[2].value=='暂停' and full[7].value==0
    assert ws['I4'].value=='=COUNTIF(C4:G5,"√")/2'
    summary=next(r for r in ws.iter_rows() if r[0].value=='汇总')
    assert summary[7].value==2 and summary[8].value==1
    assert fetch_one('SELECT status FROM members WHERE id=?',(f['paused_id'],))==original
    assert fetch_one('SELECT COUNT(*) AS n FROM learning_credit_entries WHERE member_id=?',(f['member_id'],))['n']==0
    audit=fetch_one("SELECT after_json FROM audit_logs WHERE action='learning.reading_weekly.export' AND org_unit_id=? ORDER BY id DESC LIMIT 1",(f['class_id'],))
    assert json.loads(audit['after_json'])['ledger_write'] is False


def test_missing_days_are_pending_explicit_incomplete_is_zero_and_overlap_deduplicates(reading_fixture):
    f=reading_fixture; save(f,[('2026-10-05','是'),('2026-10-06','否')]); save(f,[('2026-10-05','是')],'overlap.xlsx')
    ws=export(f,[pause(f['paused_id'])]).active
    member=next(r for r in ws.iter_rows() if r[1].value==f['name'])
    assert [c.value for c in member[2:7]]==['√','×','×','×','×']
    assert member[3].fill.fgColor.rgb == '00FFFF00'
    assert member[7].value==0.2
    summary=next(r for r in ws.iter_rows() if r[0].value=='汇总')
    assert summary[7].value==1 and summary[8].value==0.2
    ws=export(f,[pause(f['paused_id'],end='2026-10-06')],end='2026-10-06').active
    assert ws['H4'].value is None  # Only two daily columns, percentages move left.
    member=next(r for r in ws.iter_rows() if r[1].value==f['name'])
    assert member[4].value==0.5


def test_late_completion_wins_over_older_unsubmitted_and_repeated_exports(reading_fixture):
    f=reading_fixture
    save(f,[('2026-10-05','否')],'before.xlsx')
    save(f,[('2026-10-05','是')],'completed.xlsx')
    for _ in range(5):
        ws=export(f,[pause(f['paused_id'])]).active
        row=next(r for r in ws.iter_rows() if r[1].value==f['name'])
        assert [c.value for c in row[2:7]]==['√','×','×','×','×']
        assert row[7].value==0.2


def test_teacher_with_formal_class_is_counted_once_and_external_teacher_is_not(reading_fixture):
    f=reading_fixture; save(f,[('2026-10-05','是')])
    staff=[{'id':f['member_id'],'name':f['name'],'appointment_key':'volunteer_class_counselor'},
           {'id':99999999,'name':'合成外班师资','appointment_key':'volunteer_deputy_class_teacher'}]
    with patch.object(weekly,'_staff',return_value=staff):
        ws=export(f,[pause(f['paused_id'])]).active
    text='\n'.join(str(c.value or '') for row in ws for c in row)
    assert '本班学员，按所属小组计入统计' in text
    assert '非本班学籍，仅展示师资' in text
    summary=next(r for r in ws.iter_rows() if r[0].value=='汇总')
    assert summary[7].value==1 and summary[8].value==0.2


def test_november_lapse_keeps_october_reading_roster(reading_fixture):
    f=reading_fixture;save(f,[('2026-10-05','是')])
    with transaction() as c:
        execute(c,"UPDATE members SET status='INACTIVE' WHERE id=?",(f['member_id'],))
        execute(c,"INSERT INTO member_change_history(member_id,change_type,before_json,after_json,changed_by,changed_at) VALUES(?,'RENEWAL_EXPIRY','{}',?,NULL,'2026-11-01')",(f['member_id'],json.dumps({'effective_on':'2026-11-01'})))
    # The month-end synchronizer may receive October data after the lapse.
    save(f,[('2026-10-06','是')],'historical-backfill.xlsx')
    ws=export(f,[pause(f['paused_id'])]).active
    person=next(r for r in ws.iter_rows() if r[1].value==f['name'])
    assert person[2].value=='√' and person[3].value=='√'
    with pytest.raises(AssertionError):
        save(f,[('2026-11-02','是')],'after-lapse.xlsx')


def test_adjusted_workday_is_included_and_no_fake_weekend_target(reading_fixture):
    f=reading_fixture; save(f,[(f'2026-10-{d:02}','是') for d in range(5,11)])
    ws=export(f,[pause(f['paused_id'],end='2026-10-11')],end='2026-10-11').active
    assert ws['H2'].value.date()==date(2026,10,10) and ws['H3'].value=='周六'
    assert ws['I4'].value==1
    summary=next(r for r in ws.iter_rows() if r[0].value=='汇总')
    assert summary[8].value==6 and summary[9].value==1


def test_pauses_roster_and_export_revalidate_scope_and_permissions(reading_fixture):
    f=reading_fixture; save(f,[('2026-10-05','是')])
    with patch.object(sources,'_has_scope',return_value=False):
        with pytest.raises(PermissionError): export(f)
        with pytest.raises(PermissionError): weekly.roster(f['actor'],f['class_id'],'2026-10-05','2026-10-09')
    with patch.object(credits,'user_context',return_value={'permissions':['exports:normal']}),pytest.raises(PermissionError): export(f)
    with pytest.raises(ValueError,match='不在'): export(f,[pause(99999999)])
    with pytest.raises(ValueError,match='区间'): export(f,[pause(f['member_id'],'2026-10-04')])
    assert TestClient(app).post('/api/v1/learning-credits/excel/reading-weekly-export',json={}).status_code==401
    app.dependency_overrides[current_user]=lambda:{'id':f['actor'],'permissions':credits.user_context(f['actor'])['permissions']}
    try:
        params={'class_id':f['class_id'],'occurred_from':'2026-10-05','occurred_to':'2026-10-09'}
        client=TestClient(app)
        result=client.get('/api/v1/learning-credits/excel/reading-weekly-roster',params=params)
        assert result.status_code==200 and len(result.json()['data']['members'])==2
        assert 'phone' not in result.text
        response=client.post('/api/v1/learning-credits/excel/reading-weekly-export',json={**params,'pauses':[pause(f['paused_id'])]})
        assert response.status_code==200 and response.content[:2]==b'PK'
        with patch.object(sources,'_has_scope',return_value=False):
            assert client.post('/api/v1/learning-credits/excel/reading-weekly-export',json=params).status_code==403
    finally: app.dependency_overrides.pop(current_user,None)


def test_calendar_missing_and_cross_month_fail_explicitly(reading_fixture):
    f=reading_fixture
    with pytest.raises(ValueError,match='跨月'): weekly.period('2026-10-26','2026-11-01')
    with pytest.raises(ValueError,match='自然周'): weekly.period('2026-10-05','2026-10-12')
    with patch.object(activity,'is_workday',return_value=None),pytest.raises(ValueError,match='日历'): export(f)


def test_no_saved_source_exports_pending_instead_of_false_absences(reading_fixture):
    f = reading_fixture
    ws = export(f).active
    member = next(row for row in ws.iter_rows() if row[1].value == f['name'])
    assert [cell.value for cell in member[2:7]] == ['待同步'] * 5
    assert member[7].value == '待核对'
    summary = next(row for row in ws.iter_rows() if row[0].value == '汇总')
    assert summary[8].value == '待核对'
    assert '来源缺失' in '\\n'.join(str(cell.value or '') for row in ws for cell in row)
    assert fetch_one('SELECT COUNT(*) AS n FROM learning_credit_entries WHERE member_id=?', (f['member_id'],))['n'] == 0


def test_unmatched_sources_do_not_block_complete_groups_and_names_stay_literal(reading_fixture):
    f=reading_fixture; iid=save(f,[(f'2026-10-{d:02}','是') for d in range(5,10)])
    with transaction() as c:
        row=execute(c,'SELECT source_snapshot_json FROM learning_credit_source_imports WHERE id=?',(iid,)).fetchone()
        snapshot=json.loads(row['source_snapshot_json']); snapshot['ignored_rows']=[{'excel_row':99,'reasons':['身份待核对']}]
        execute(c,'UPDATE learning_credit_source_imports SET source_snapshot_json=? WHERE id=?',(json.dumps(snapshot),iid))
        execute(c,"UPDATE members SET name='=HYPERLINK(\"https://example.invalid\")' WHERE id=?",(f['member_id'],))
    ws=export(f,[pause(f['paused_id'])]).active
    member=next(r for r in ws.iter_rows() if isinstance(r[1].value,str) and r[1].value.startswith('=HYPERLINK'))
    assert member[1].data_type=='s' and member[7].value==1 and ws['I4'].value=='=COUNTIF(C4:G5,"√")/5'
    assert all(c.value.startswith('=COUNTIF(') for row in ws for c in row if c.data_type=='f')
    assert '1条' in '\n'.join(str(c.value or '') for row in ws for c in row)


def test_reading_export_does_not_transfer_frozen_workbook_per_daily_row(reading_fixture):
    f=reading_fixture;iid=save(f,[('2026-10-05','是')])
    with transaction() as c:
        raw=execute(c,'SELECT source_snapshot_json FROM learning_credit_source_imports WHERE id=?',(iid,)).fetchone()
        snapshot=json.loads(raw['source_snapshot_json']);snapshot['ignored_rows']=[{'reason':'synthetic'}];snapshot['padding']='synthetic'*100000
        execute(c,'UPDATE learning_credit_source_imports SET source_snapshot_json=? WHERE id=?',(json.dumps(snapshot),iid))
        metadata=weekly.source_metadata(c,[iid]*2000)
        assert len(metadata)==1 and metadata[0]['ignored_count']==1 and 'source_snapshot_json' not in metadata[0]
    from app.db import execute as real_execute
    with patch.object(weekly,'execute',wraps=real_execute) as query:
        export(f,[pause(f['paused_id'],end='2026-10-05')],end='2026-10-05')
    joined=[call.args[1] for call in query.call_args_list if 'JOIN learning_credit_source_imports' in call.args[1]]
    assert joined and all('source_snapshot_json' not in sql for sql in joined)


def _monthly_sources(f, omit=()):
    # Five weeks with irregular workdays and one adjusted Saturday.
    workdays = {2, 5, 6, 10, 13, 21, 28}
    _calendar(f, year=2026, label="monthly-"+f["suffix"],
              day_types={f"2026-10-{d:02}": "ADJUSTED_WORKDAY" if d == 10 else
                         "NORMAL_WORKDAY" if d in workdays else "WEEKEND" for d in range(1, 32)})
    save(f, [(f"2026-10-{d:02}", "否" if d in (5, 21) else "是") for d in sorted(workdays - set(omit))])
    save(f, [("2026-10-06", "是")], "重复来源.xlsx")


def test_monthly_reading_totals_weighted_with_pauses_and_duplicate_sources(reading_fixture):
    f = reading_fixture
    _monthly_sources(f)
    path = "/api/v1/learning-credits/excel/reading-monthly-"
    selection = {"class_id": f["class_id"], "month": "2026-10"}
    payload = {**selection, "pauses": [pause(f["paused_id"], "2026-10-06", "2026-10-31")]}
    with TestClient(app) as client:
        assert client.post(path + "export", json=payload).status_code == 401
        app.dependency_overrides[current_user] = lambda: credits.user_context(f["actor"])
        try:
            roster = client.get(path + "roster", params=selection).json()["data"]
            assert len(roster["members"]) == 2 and roster["occurred_to"] == "2026-10-31"
            result = client.post(path + "export", json=payload)
            assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
            with patch.object(sources, "effective_scope", return_value=set()):
                assert client.post(path + "export", json=payload).status_code == 403
                assert client.get(path + "roster", params=selection).status_code == 403
            assert client.post(path + "export", json={**selection, "month": "2026-13"}).status_code == 400
            assert client.post(path + "export", json={**selection, "pauses": [pause(999999999)]}).status_code == 400
        finally:
            app.dependency_overrides.pop(current_user, None)
    book = load_workbook(io.BytesIO(result.content), data_only=True)
    assert book.sheetnames == ["每月读书打卡统计", "学习小组完成率"]
    sheet, summary = book.worksheets
    assert [c.value for c in sheet[2][-4:]] == list(monthly.TAIL)
    assert "10月10日" in [c.value for c in sheet[2]] and "10月11日" not in [c.value for c in sheet[2]]
    member = next(r for r in sheet.iter_rows(values_only=True) if r[1] == f["name"])
    assert member[-4:] == (7, 2, 5, pytest.approx(5/7))
    assert [c.value for c in sheet[6][-4:]] == [9, 4, 5, pytest.approx(5/9)]
    assert summary["C2"].value.startswith("第一周") and summary["G2"].value.startswith("第五周")
    assert [c.value for c in summary[3][2:]] == [0.5, 0.5, 1, 0, 1, pytest.approx(5/9)]
    assert summary["H5"].value == pytest.approx(5/9)
    assert summary["B4"].value == "学习分享率" and summary["H6"].value == "待补充"
    assert fetch_one("SELECT id FROM audit_logs WHERE action='learning.reading_monthly.export' AND org_unit_id=?",
                     (f["class_id"],))


def test_monthly_unsourced_week_is_pending_and_exempt_days_never_count(reading_fixture):
    f = reading_fixture
    _monthly_sources(f, omit=[21])
    sheet, summary = load_workbook(io.BytesIO(monthly.export_monthly(f["actor"], f["class_id"], "2026-10"))).worksheets
    assert summary["F3"].value == "待核对" and summary["H5"].value == "待核对"
    assert summary["E3"].value == 0.5
    assert [c.value for c in sheet[6][-4:]] == [14, 7, 5, "待核对"]
    with transaction() as c:
        execute(c, "UPDATE org_units SET name='观摩组' WHERE id=?", (f["group_id"],))
    sheet, summary = load_workbook(io.BytesIO(monthly.export_monthly(f["actor"], f["class_id"], "2026-10"))).worksheets
    assert [c.value for c in sheet[6][-4:]] == [0, 0, 0, "—"]
    assert summary["H3"].value == summary["H5"].value == "—"


def test_monthly_six_natural_weeks_and_partial_last_week():
    data = {"start": date(2027, 8, 1), "end": date(2027, 8, 31),
            "days": [date(2027, 8, d) for d in (2, 6, 10, 16, 23, 30, 31)]}
    weeks = list(monthly._weeks(data))
    assert len(weeks) == 6 and weeks[0][1] == [] and weeks[-1][1] == [5, 6]
    assert monthly._counts([], [])[3] == "—"


def test_monthly_class_uses_person_days_across_unequal_groups():
    data = {"class_name": "示例班", "start": date(2026, 12, 1), "end": date(2026, 12, 8),
            "days": [date(2026, 12, d) for d in (1, 2, 7, 8)], "pending": False, "ignored": 0,
            "groups": [{"name": "甲组", "members": [{"name": "=示例", "values": ["√", "√", "暂停", "暂停"]}]},
                       {"name": "乙组", "members": [{"name": "乙", "values": ["×", "×", "√", "√"]},
                                                  {"name": "丙", "values": ["不在本班", "×", "√", "×"]}]}]}
    detail, summary = load_workbook(io.BytesIO(monthly.build_workbook(data))).worksheets
    assert detail["B4"].data_type == "s"
    assert [summary.cell(i, 5).value for i in (3, 5, 7)] == [1, pytest.approx(3/7), pytest.approx(5/9)]
    assert summary["C7"].value == pytest.approx(2/5)
    assert summary["D7"].value == pytest.approx(3/4)
    assert [c.value for c in detail[7][-4:]] == [9, 4, 5, pytest.approx(5/9)]
