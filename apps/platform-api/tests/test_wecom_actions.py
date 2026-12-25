"""Real IAM, Agent authentication, domain writes and audit in a disposable test database."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.security import create_token
from app.db import execute, fetch_one, transaction
from app.main import app
from app.services import wecom_actions
from app.services.iam import create_user, user_context
from app.services.members import create_member
from test_wecom_pilot import deliver, frame, write_bindings

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wecom_bot.actions import parse_command
from wecom_bot.dialog import Session
from wecom_bot.platform import CST, Notice
from wecom_bot.schedules import ScheduleBook, stamp
from wecom_bot.worker import Worker

BASE = "/api/wecom/v1/actions/"


@pytest.fixture()
def pilot(tmp_path, monkeypatch):
    key, secret, org = uuid4().hex, uuid4().hex, uuid4().hex
    monkeypatch.setenv("WECOM_ACTION_SECRET", key)
    monkeypatch.setenv("WECOM_ALLOWED_ACTIONS", "record,task,invite")
    monkeypatch.setenv("AGENT_API_ENABLED", "true")
    monkeypatch.setenv("AGENT_CLIENT_ID", "pilot")
    monkeypatch.setenv("AGENT_CLIENT_SECRET", secret)
    monkeypatch.setenv("VOLUNTEER_SERVICE_INVITATIONS_ENABLED", "true")
    admin = int(fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"])
    now = datetime.now(UTC).isoformat()
    with transaction() as conn:
        execute(conn, "INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) "
                "VALUES (?,?,?,'REGIONAL_CENTER','org-suzhou',1,?,?)",
                (org, org, "演练分中心", now, now))
    # Distinct Chinese display names are required by the invitation command.
    suffix = "".join(chr(0x4e00 + int(h, 16)) for h in org[:7])
    entries = []
    for uid in ("甲", "乙"):
        actor = create_user(admin, username=uid + org[:10], display_name=uid + suffix,
                            password=uuid4().hex, roles=["ops_center_operations"],
                            scopes=[{"scope_type": "SUBTREE", "org_unit_id": org}])
        token = create_token(actor, user_context(actor)["token_version"], "access", timedelta(minutes=5))
        entries.append((uid, actor, token))
    mid = create_member(admin, member_code="op-" + org[:10], name="演练小陈",
                        org_unit_id=org, development_org_unit_id=None,
                        phone=f"139{int(org[:8], 16) % 100000000:08d}")
    path = tmp_path / "binding.json"
    write_bindings(path, entries)
    clock = [datetime.now(CST)]
    with TestClient(app) as client:
        worker = Worker("pilot", "corp", path, "pilot", secret, client, action_secret=key,
                        book=ScheduleBook(tmp_path / "schedule.json"), clock=lambda: clock[0])
        headers = {"Authorization": "Bearer " + entries[0][2], "X-Agent-Client-ID": "pilot",
                   "X-Agent-Client-Secret": secret, "X-Agent-Channel": "wecom",
                   "X-Agent-Session-ID": uuid4().hex, "X-WeCom-Action-Secret": key}
        yield SimpleNamespace(
            actor=entries[0][1], mid=mid, path=path, entries=entries, clock=clock,
            client=client, worker=worker, headers=headers, who=entries[1][0] + suffix,
            task={"kind": "task", "at": stamp(clock[0] + timedelta(days=1)), "member_id": mid},
            ask=lambda text, uid="甲": deliver(worker, frame(uid, text)),
        )


def code(preview):
    match = re.search("确认 ([0-9]{6})", preview)
    assert match, preview
    return "确认 " + match[1]


def decision(pilot, command):
    r = pilot.client.post(BASE + "prepare", headers=pilot.headers, json=command)
    assert r.status_code == 200, r.status_code
    data = r.json()["data"]
    return {k: data[k] for k in ("proof", "code")} | {"command": command}


def count(pilot, table="followup_tasks"):
    return fetch_one(f"SELECT COUNT(*) AS n FROM {table} WHERE member_id=?", (pilot.mid,))["n"]


def test_chat_task_then_record_edit_cancel_and_repeat(pilot):
    p = pilot
    create = p.ask("给演练小陈学长创建回访任务，明天十点")
    assert "个人电话回访" in create and count(p) == 0
    assert "有效" in p.ask(code(create), "乙")
    assert "完整确认码" in p.ask("确认")
    assert "办理成功" in p.ask(code(create))
    assert "有效" in p.ask(code(create)) and count(p) == 1
    first = p.ask("刚刚和他通了电话，明天十点再联系")
    assert "已接通" in first
    second = p.ask("改到下午三点")
    assert "15:00" in second and count(p, "followup_records") == 0
    if code(first) != code(second):
        assert "完整确认码" in p.ask(code(first))
    assert "跟进记录#" in p.ask(code(second))
    row = fetch_one("SELECT * FROM followup_records WHERE member_id=?", (p.mid,))
    assert row["outcome_code"] == "CONNECTED" and row["created_by"] == p.actor
    assert str(row["next_followup_at"])[11:16] == "15:00"
    third = p.ask("记录电话未接通")
    assert "保持不变" in third
    assert "已取消" in p.ask("取消")
    assert "有效" in p.ask(code(third)) and count(p, "followup_records") == 1
    assert "跟进记录#" in p.ask(code(p.ask("记录电话未接通")))
    assert str(fetch_one("SELECT next_followup_at FROM followup_tasks WHERE member_id=?",
                         (p.mid,))["next_followup_at"])[11:16] == "15:00"


def test_assignment_is_an_invitation(pilot):
    p = pilot
    preview = p.ask("明天上午十点回访演练小陈学长，交给" + p.who)
    assert "待本人接受" in preview
    assert "待本人接受" in p.ask(code(preview))
    task = fetch_one("SELECT * FROM followup_tasks WHERE member_id=?", (p.mid,))
    assert task["assigned_user_id"] == p.entries[1][1]
    assert fetch_one("SELECT status FROM followup_service_invitations WHERE task_id=?",
                     (task["id"],))["status"] == "PENDING"
    assert "没有唯一" in p.ask("刚给演练小陈学长打了电话，已接通", "乙")
    assert count(p, "followup_records") == 0


def test_replay_integrity_and_actor_binding(pilot):
    p = pilot
    d = decision(p, p.task)
    post = lambda body, **extra: p.client.post(BASE + "commit", headers=p.headers | extra, json=body)
    assert post(d, **{"X-Agent-Session-ID": "other"}).status_code == 403
    assert post(d, Authorization="Bearer " + p.entries[1][2]).status_code == 403
    assert post(d | {"command": p.task | {"at": stamp(p.clock[0] + timedelta(days=3))}}).status_code == 403
    assert post(d | {"code": str((int(d["code"]) + 1) % 1000000).zfill(6)}).status_code == 403
    assert count(p) == 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, [d, d]))
    assert sorted(r.json()["data"]["replayed"] for r in responses) == [False, True]
    assert count(p) == 1
    assert post(decision(p, p.task)).status_code == 409
    audit = fetch_one("SELECT after_json FROM audit_logs WHERE action=? AND resource_id=?",
                      (wecom_actions.RECEIPT, str(p.mid)))["after_json"]
    assert d["proof"] not in audit and "演练小陈" not in audit and "access_token" not in audit


def test_cancel_disable_and_revocation(pilot, monkeypatch):
    p = pilot
    d = decision(p, p.task)
    post = lambda stage: p.client.post(BASE + stage, headers=p.headers, json=d)
    assert post("cancel").status_code == 200
    assert post("commit").status_code == 409
    d = decision(p, p.task)
    monkeypatch.setenv("WECOM_ALLOWED_ACTIONS", "record")
    assert post("commit").status_code == 403
    monkeypatch.setenv("WECOM_ALLOWED_ACTIONS", "task")
    with transaction() as conn:
        execute(conn, "DELETE FROM data_scope_grants WHERE user_id=?", (p.actor,))
    assert post("commit").status_code == 403
    assert count(p) == 0


def test_confirmation_expires_and_disabled_production(pilot, monkeypatch):
    p = pilot
    preview = p.ask("明天上午十点回访演练小陈学长")
    p.worker.sessions["甲"][1].pending.expires = 0
    assert "有效" in p.ask(code(preview))
    assert count(p) == 0
    for key, value in (("APP_ENV", "production"), ("DEPLOYMENT_READ_ONLY", "true"),
                       ("WECOM_ALLOWED_ACTIONS", ""), ("WECOM_ACTION_SECRET", "")):
        with monkeypatch.context() as patcher:
            patcher.setenv(key, value)
            assert p.client.post(BASE + "prepare", headers=p.headers, json=p.task).status_code == 404
    for header in ("X-WeCom-Action-Secret", "X-Agent-Session-ID", "X-Agent-Channel"):
        assert p.client.post(BASE + "prepare", headers=p.headers | {header: "api" if
                             header == "X-Agent-Channel" else ""}, json=p.task).status_code == 403


def test_no_partial_write_on_receipt_failure(pilot, monkeypatch):
    p = pilot
    d = decision(p, p.task)

    def fail(*args, **kwargs):
        raise ValueError("failed")

    monkeypatch.setattr(wecom_actions, "write_audit", fail)
    assert p.client.post(BASE + "commit", json=d, headers=p.headers).status_code == 400
    assert count(p) == 0


def test_multiple_tasks_require_selection_and_preserve_original_time(pilot):
    p = pilot
    for hour in ("九", "十"):
        assert "成功" in p.ask(code(p.ask(f"明天{hour}点回访演练小陈学长")))
    assert "没有唯一" in p.ask("记录电话未接通")
    task = fetch_one("SELECT MIN(id) AS task FROM followup_tasks WHERE member_id=?", (p.mid,))["task"]
    preview = p.ask(f"刚给演练小陈学长打了电话，已接通，约好后天上午十点再聊。任务#{task}")
    assert f"任务#{task}" in preview
    assert "办理成功" in p.ask(code(preview))
    assert fetch_one("SELECT task_id FROM followup_records WHERE member_id=?", (p.mid,))["task_id"] == task


def test_offline_plans_never_switch_to_live_and_cannot_reach_model(pilot):
    p = pilot
    p.worker.classifier = lambda _: pytest.fail("action reached model")
    preview = p.ask("每天八点给我发运营简报")
    assert "离线演练" in preview
    assert "离线" in p.ask(code(preview))
    p.clock[0] = (p.clock[0] + timedelta(days=1)).replace(hour=8)
    p.worker.push = True
    assert not p.worker.book.due(p.clock[0])
    assert "未识别" in p.ask("给所有人群发提醒")
    assert "敏感" in p.ask("提醒我联系" + "8" * 11)


def test_server_rejects_expired_proof_and_unknown_fields(pilot, monkeypatch):
    p = pilot
    d = decision(p, p.task)
    from app.core import security

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(minutes=6)

    # Only the confirmation should expire, so issue a longer-lived access token.
    token = create_token(p.actor, user_context(p.actor)["token_version"], "access", timedelta(hours=1))
    monkeypatch.setattr(security, "datetime", Later)
    headers = p.headers | {"Authorization": "Bearer " + token}
    assert p.client.post(BASE + "commit", headers=headers, json=d).status_code == 400
    assert p.client.post(BASE + "prepare", headers=headers,
                         json=p.task | {"assigned_user_id": p.actor}).status_code == 422
    assert count(p) == 0


def test_response_loss_reuses_original_receipt_and_detects_stale_task(pilot, monkeypatch):
    p = pilot
    original = p.client.post
    def lose(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[0].endswith("/commit"):
            raise httpx.ReadTimeout("lost")
        return result

    confirm = code(p.ask("明天十点回访演练小陈学长"))
    with monkeypatch.context() as patcher:
        patcher.setattr(p.client, "post", lose)
        assert "未核实" in p.ask(confirm)
    assert "原回执" in p.ask(confirm)
    assert count(p) == 1
    record = code(p.ask("记录电话已接通"))
    with transaction() as conn:
        execute(conn, "UPDATE followup_tasks SET status='CLOSED' WHERE member_id=?", (p.mid,))
    assert "没有唯一" in p.ask(record)
    assert count(p, "followup_records") == 0


def test_durable_schedule_and_private_delivery(pilot):
    p = pilot
    p.worker.push = True
    p.clock[0] = datetime(2026, 12, 31, 23, 55, tzinfo=CST)
    for cmd in ("每天早上八点给我发运营简报", "明天八点提醒我回访演练小陈学长"):
        assert "已登记" in p.ask(code(p.ask(cmd)))
    assert "没有待执行" in p.ask("我的提醒", "乙")
    contents = p.worker.book.path.read_text(encoding="utf-8")
    assert "演练小陈" not in contents and p.entries[0][2] not in contents
    p.worker.book = ScheduleBook(p.worker.book.path)
    p.clock[0] = datetime(2027, 1, 1, 8, 0, tzinfo=CST)
    sent = []

    async def send(uid, data):
        sent.append((uid, data["markdown"]["content"]))

    p.worker.push = False
    asyncio.run(p.worker.dispatch(send))
    assert not sent
    p.worker.push = True
    asyncio.run(p.worker.dispatch(send))
    asyncio.run(p.worker.dispatch(send))
    assert [s[0] for s in sent] == ["甲", "甲"]
    assert "简报" in sent[0][1] and "2027-01-01" in sent[0][1] and "演练小陈" in sent[1][1]
    p.clock[0] += timedelta(days=1)
    asyncio.run(p.worker.dispatch(send))
    asyncio.run(p.worker.dispatch(send))
    assert len(sent) == 3 and "2027-01-02" in sent[2][1]
    listing = p.ask("我的提醒")
    assert "运营简报" in listing and "回访提醒" not in listing
    remove = "取消提醒" + listing.split()[0]
    assert "未找到" in p.ask(remove, "乙")
    assert "已取消" in p.ask(code(p.ask(remove)))
    assert "没有待执行" in p.ask("我的提醒")


def test_revoked_binding_and_send_timeout_do_not_leak_or_repeat(pilot):
    p = pilot
    p.worker.push = True
    for cmd in ("明天十点提醒我查看待办", "明天十点提醒我回访演练小陈学长"):
        p.ask(code(p.ask(cmd)))
    p.clock[0] = (p.clock[0] + timedelta(days=1)).replace(hour=10, minute=0)
    calls = []

    async def lost(uid, data):
        calls.append(uid)
        raise TimeoutError()

    with transaction() as conn:
        execute(conn, "DELETE FROM data_scope_grants WHERE user_id=?", (p.actor,))
    asyncio.run(p.worker.dispatch(lost))
    assert calls == ["甲"]
    write_bindings(p.path, p.entries[1:])
    asyncio.run(p.worker.dispatch(lost))
    assert calls == ["甲"]
    statuses = [r["status"] for r in json.loads(p.worker.book.path.read_text())["jobs"]]
    assert sorted(statuses) == ["missed", "uncertain"]


def test_relative_dates_and_reject_invalid_times():
    now = datetime(2026, 12, 27, 21, 7, tzinfo=CST)
    session = Session(member=1)
    for query, expected in [
        ("下周一提醒我继续跟进", "2026-12-28T09:00"),
        ("每天早上八点给我发运营简报", "2026-12-28T08:00"),
        ("刚刚和他通了电话明天下午两点半再联系", "2026-12-28T14:30"),
    ]:
        assert parse_command(None, session, query, now)["at"] == expected
    for query in ("今天十点提醒我查看待办", "明天25:00提醒我回访他"):
        with pytest.raises(Notice):
            parse_command(None, session, query, now)
