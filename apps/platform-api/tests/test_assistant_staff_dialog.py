"""A query token carries filters, never a cached result or authority to perform work."""
from datetime import date
from unittest.mock import Mock, patch

import pytest

from app.core.security import decode_token
from app.services import assistant_staff_queries as queries
from test_wecom_actions import pilot


def test_continuation_uses_org_id_and_rechecks_private_scope(pilot):
    actor = pilot.actor
    permit = Mock()
    def ask(q, token=None):
        return queries.dialog(actor, "wecom:a", q, permit, token)
    with patch.object(queries, "datetime") as clock, \
            patch.object(queries, "reading_exceptions") as exceptions, \
            patch.object(queries, "count_new_members", return_value=2) as count, \
            patch.object(queries, "members") as members:
        clock.now.return_value.date.return_value = date(2027, 1, 20)
        members.list_member_org_catalog.return_value = {"units": [
            dict(id="k", name="昆山分中心", unit_type="REGIONAL_CENTER"),
            dict(id="w", name="吴江分中心", unit_type="REGIONAL_CENTER")]}
        members.list_members_page.return_value = {"summary": {"active_count": 15}}
        exceptions.return_value = dict(rows=[dict(member_id=i, name="学员" + str(i), class_name="甲班",
                                                  missed=7) for i in range(13)], pending=True, cutoff="2027-01-19")
        assert "请先" in ask("其中本月新增多少人")["text"]
        roster = ask("帮我查一下昆山分中心在册多少人？")
        assert "15 人" in roster["text"]
        token = roster["query_context"]
        assert decode_token(token, queries.SESSION)["filters"]["org_id"] == "k"
        assert "失效" in ask("下一页", "not-a-token")["text"]
        with pytest.raises(PermissionError):
            queries.dialog(actor, "wecom:b", "今天谁过生日", permit, token)
        with pytest.raises(PermissionError):
            queries.dialog(actor + 1, "wecom:a", "今天谁过生日", permit, token)
        more = ask("其中本月新增多少人", token)
        count.assert_called_once_with(actor, "k", "2027-01", active_only=True)
        assert "昆山分中心" in more["text"] and "2 人" in more["text"]
        reading = ask("帮我列出学习异常人员", more["query_context"])
        exceptions.assert_called_once_with(actor, "k", "2027-01")
        assert all(w in reading["text"] for w in ("13 人", "7 天", "待核对", "1/2"))
        assert "学员12" not in reading["text"]
        page = ask("下一页", reading["query_context"])
        assert "学员12" in page["text"] and "2/2" in page["text"]
        assert "最后一页" in ask("下一页", page["query_context"])["text"]
        month = ask("上个月呢", page["query_context"])
        exceptions.assert_called_with(actor, "k", "2026-12")
        assert "1/2" in month["text"]
        count_only = ask("学习异常有多少人", page["query_context"])
        assert "学员12" not in count_only["text"] and "学员0" not in count_only["text"]
        other = ask("那吴江分中心呢", token)
        assert "吴江分中心" in other["text"]
        assert "未能" in ask("那不存在分中心呢", token)["text"]
        members.list_member_org_catalog.return_value = {"units": []}
        assert "未能" in ask("其中本月新增多少人", token)["text"]
        count.assert_called_once()
        members.list_member_org_catalog.return_value = {"units": [
            dict(id="k", name="昆山分中心", unit_type="REGIONAL_CENTER")]}
        with patch.object(queries.plans, "scoped_birthdays", return_value=[]):
            brief = ask("昆山分中心运营简报")["text"]
            assert all(word in brief for word in ("在册学员 15", "新增且仍在册 2", "0 位", "学习异常 13", "待核对"))
            exceptions.side_effect = PermissionError()
            assert "学习异常统计未获授权" in ask("昆山分中心运营简报")["text"]


def test_birthdays_follow_filter_and_do_not_store_names(pilot):
    with patch.object(queries, "datetime") as clock, patch.object(queries.plans, "scoped_birthdays") as rows:
        clock.now.return_value.date.return_value = date(2026, 12, 31)
        rows.side_effect = [[], [dict(member_id=1, name="跨年学长", due_date="2027-01-01", birthday="01-01")]]
        def ask(text, context=None):
            return queries.dialog(pilot.actor, "wecom:demo", text, Mock(), context)
        today = ask("今天谁过生日")
        tomorrow = ask("明天呢", today["query_context"])
        assert "跨年学长" in tomorrow["text"]
        claims = decode_token(tomorrow["query_context"], queries.SESSION)
        assert claims["exp"] - claims["iat"] == 600
        assert "跨年学长" not in str(claims) and "明天呢" not in str(claims)
        assert "核对查询条件" in ask("自动初审入塾申请", today["query_context"])["text"]
