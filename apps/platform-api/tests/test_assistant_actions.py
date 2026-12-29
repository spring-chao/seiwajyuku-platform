from datetime import datetime, UTC
from uuid import uuid4

from app.db import execute, fetch_one, transaction
from test_wecom_actions import pilot

PATH = "/api/v1/assistant/operations"


def test_private_business_questions(pilot):
    from datetime import date
    from unittest.mock import Mock, patch
    from app.services import assistant_actions as actions, assistant_staff_queries as queries
    actor = pilot.actor
    permit = Mock()
    def ask(text):
        return queries.answer(actor, text, permit, today=date(2026, 12, 31))
    with transaction() as c:
        execute(c, "UPDATE members SET birthday='1990-12-31' WHERE id=?", (pilot.mid,))
    assert "演练小陈" in ask("今天生日有哪些")
    permit.assert_called_once_with(actor, "plans:read")
    assert "1990" not in ask("今天谁过生日")
    assert "演练小陈" not in ask("今天有几位学长过生日")
    assert "1 位" in ask("本月生日有几人")
    assert "0 位" in ask("明天谁过生日")
    assert "演练小陈" in ask("演练分中心今天谁过生日")
    assert "未能" in ask("不存在分中心今天谁过生日")
    assert "1 人" in ask("帮我查一下演练分中心在册多少人？")
    assert "待收款" in ask("入塾申请统计")
    with patch("app.services.assistant_new_members.business_today", return_value=date(2026, 12, 31)):
        assert "当前在册学员中" in ask("本月新增在册多少人")
    assert "核对查询条件" in ask("上季度新增在册多少人")
    with patch.object(queries.plans, "scoped_birthdays") as rows:
        rows.side_effect = [[], [dict(member_id=5, due_date="2027-01-01", birthday="01-01", name="跨年学长")] * 2]
        reply = ask("本周谁过生日")
        assert reply.count("跨年学长") == 1 and "1 位" in reply
    with patch.object(actions, "auto_review") as review:
        assert "核对查询条件" in actions.run(actor, "wecom:test", "业务查询 自动初审入塾申请")["text"]
        review.assert_not_called()


def send(p, text, **kwargs):
    return p.client.post(PATH, headers=p.headers, json={"text": text, **kwargs})


def decide(p, preview, action="确认办理"):
    return send(p, action, proof=preview["proof"], code=preview["code"])


def test_staff_care_needs_preview_confirm_and_cannot_repeat(pilot):
    p = pilot
    assert p.client.post(PATH, json={"text": "测试通知"}).status_code == 401
    assert send(p, "测试通知").json()["data"]["text"] != "小塾通知测试"
    cmd = f"明天10点回访#{p.mid}"
    assert send(p, cmd, arbitrary=True).status_code == 422
    preview = send(p, cmd).json()["data"]
    assert "尚未提交" in preview["text"]
    assert not fetch_one("SELECT id FROM followup_tasks WHERE member_id=?", (p.mid,))
    assert "已取消" in decide(p, preview, "取消办理").json()["data"]["text"]
    assert "已处理" in decide(p, preview).json()["data"]["text"]
    preview = send(p, cmd).json()["data"]
    wrong = "000000" if preview["code"] != "000000" else "111111"
    assert send(p, "确认办理", proof=preview["proof"], code=wrong).status_code == 403
    assert "已办理" in decide(p, preview).json()["data"]["text"]
    assert "已处理" in decide(p, preview).json()["data"]["text"]
    assert "已有" in send(p, cmd).json()["data"]["text"]
    assert fetch_one("SELECT COUNT(*) AS n FROM followup_tasks WHERE member_id=?", (p.mid,))["n"] == 1
    change = send(p, f"把#{p.mid}的下次跟进时间改到明天11点").json()["data"]
    assert "11:00" in change["text"] and "电话结果" not in change["text"]
    assert "已办理" in decide(p, change).json()["data"]["text"]
    task = fetch_one("SELECT due_at,next_followup_at FROM followup_tasks WHERE member_id=?", (p.mid,))
    assert "11:00" in str(task["next_followup_at"]) and "10:00" in str(task["due_at"])
    assert not fetch_one("SELECT id FROM followup_records WHERE member_id=?", (p.mid,))
    record = send(p, f"记录#{p.mid}未接通，下次后天15点").json()["data"]
    assert "未接通" in record["text"]
    assert "已办理" in decide(p, record).json()["data"]["text"]
    row = fetch_one("SELECT outcome_code,next_followup_at FROM followup_records WHERE member_id=?", (p.mid,))
    assert row["outcome_code"] == "NO_ANSWER" and "15:00" in str(row["next_followup_at"])


def test_staff_move_preview_rechecked_and_scope_bound(pilot):
    p = pilot
    center = fetch_one("SELECT org_unit_id FROM members WHERE id=?", (p.mid,))["org_unit_id"]
    cid, gid = uuid4().hex, uuid4().hex
    now = datetime.now(UTC).isoformat()
    with transaction() as c:
        for oid, name, kind, parent in [(cid, "自动演练班", "CLASS", center), (gid, "二组", "GROUP", cid)]:
            execute(c, "INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,1,?,?)", (oid, oid, name, kind, parent, now, now))
    cmd = f"把#{p.mid}调到自动演练班二组"
    first = send(p, cmd).json()["data"]
    assert "未分班" in first["text"] and "二组" in first["text"]
    with transaction() as c:
        execute(c, "UPDATE members SET name='演练改名' WHERE id=?", (p.mid,))
    assert "已变化" in decide(p, first).json()["data"]["text"]
    assert "已办理" in decide(p, send(p, cmd).json()["data"]).json()["data"]["text"]
    row = fetch_one("SELECT class_name,group_name FROM members WHERE id=?", (p.mid,))
    assert row["class_name"] == "自动演练班" and row["group_name"] == "二组"
    preview = send(p, f"后天9点跟进#{p.mid}").json()["data"]
    with transaction() as c:
        execute(c, "DELETE FROM data_scope_grants WHERE user_id=?", (p.actor,))
    assert decide(p, preview).status_code == 403
