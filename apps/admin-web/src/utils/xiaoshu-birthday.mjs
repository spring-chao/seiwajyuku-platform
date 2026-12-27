import { catalogRows } from "./xiaoshu-count.mjs";

const dayWords =
  /今天|今日|明天|明日|后天|昨天|昨日|本周|这周|下周|本月|这个月|下个月|下月|未来7天|未来七天|\d{1,2}月\d{1,2}[日号]/;
const pageSize = 6;
const examples = ["今天生日有哪些", "明天谁过生日", "本周生日名单"];
const hint = {
  text: "可以按今天、明天、本周、本月或指定月日查在册学长生日，也可以加分中心或班级全称。",
  follow: examples
};

function dates(today, when) {
  // today comes from chinaDate(). Use UTC solely for arithmetic on civil dates.
  const d = new Date(today + "T00:00:00Z");
  const iso = date => date.toISOString().slice(0, 10);
  const add = n => {
    d.setUTCDate(d.getUTCDate() + n);
    return iso(d);
  };
  const md = when.match(/^(\d+)月(\d+)[日号]$/);
  if (md) {
    d.setUTCMonth(Number(md[1]) - 1, Number(md[2]));
    if (
      d.getUTCFullYear() !== Number(today.slice(0, 4)) ||
      d.getUTCMonth() + 1 !== Number(md[1]) ||
      d.getUTCDate() !== Number(md[2])
    )
      return;
  } else if (when.endsWith("周") || when.startsWith("未来")) {
    const offset = when.startsWith("未来")
      ? 0
      : (when === "下周" ? 7 : 0) - ((d.getUTCDay() + 6) % 7);
    return [add(offset), add(6)];
  } else if (when.endsWith("月")) {
    d.setUTCMonth(d.getUTCMonth() + Number(when.startsWith("下")), 1);
    const start = iso(d);
    d.setUTCMonth(d.getUTCMonth() + 1, 0);
    return [start, iso(d)];
  } else add({ 明天: 1, 明日: 1, 后天: 2, 昨天: -1, 昨日: -1 }[when] || 0);
  return [iso(d), iso(d)];
}

function parse(input, prior) {
  const q = input
    .replace(/[\s，。？！?!、,：:]/g, "")
    .replace(
      /^(?:小塾|你好|帮我|给我|麻烦你?|请问|请|我想知道|我想|能不能|可以|查询一下|查询|查一下|查下|查查|查看|查|看看|看一下|看下|告诉我|那|再看|换成)+/,
      ""
    )
    .replace(/[呢吗呀啊吧]+$/, "");
  if (
    prior &&
    /^(下一页|上一页|还有谁|更多|继续|名单|有哪些人|都有谁)$/.test(q)
  ) {
    return {
      ...prior,
      countOnly: false,
      page: /上一页/.test(q)
        ? Math.max(0, prior.page - 1)
        : prior.countOnly
          ? 0
          : prior.page + 1
    };
  }
  const when = q.match(dayWords)?.[0];
  const follow =
    prior &&
    !q.includes("生日") &&
    !q.includes("寿星") &&
    when &&
    [when, when + "的"].includes(q);
  if (follow) return { ...prior, when, page: 0 };
  if (!/生日|寿星/.test(q)) return;
  const all = /当前授权范围|全部授权范围/.test(q);
  const name = q
    .replace(when || "", "")
    .replace(
      /当前授权范围|全部授权范围|在册|学长|学员|成员|同学|过生日|生日|寿星|名单|哪几个人|哪几个|哪些人|哪几位|哪几名|哪些|几个人|几位|几名|几人|多少人|多少位|多少名|多少个|多少|人数|有没有|有人|都有|都是|是谁|谁|有|的|是|过|人/g,
      ""
    );
  return {
    when: when || "今天",
    name,
    all,
    page: 0,
    countOnly:
      /多少|人数|几人|几位|几名|几个人/.test(q) && !/谁|哪些|名单|哪几/.test(q)
  };
}

async function resolveScope(request, tools) {
  let id = request.id;
  if (!request.name && !request.all && !id)
    id = (await tools.memory()).read().org;
  if (!request.name && !id)
    return { label: "当前授权范围", accept: () => true };
  if (!tools.can("members:read")) return;
  const catalog = await tools.catalog();
  const matches = catalogRows(catalog).filter(item =>
    id ? item.row.id === id : item.names.includes(request.name)
  );
  if (matches.length !== 1) return;
  const { row, label } = matches[0];
  if (row.unit_type === "GROUP") return;
  const units = new Map(catalog.units.map(u => [u.id, u]));
  return {
    id: row.id,
    label,
    accept(member) {
      if (["CLASS", "SPECIAL_COHORT"].includes(row.unit_type))
        return member.class_org_unit_id === row.id;
      let current = member.org_unit_id;
      const seen = new Set();
      while (current && !seen.has(current)) {
        if (current === row.id) return true;
        seen.add(current);
        current = units.get(current)?.parent_id;
      }
      return false;
    }
  };
}

const safeLabel = s =>
  typeof s === "string"
    ? s
        .replace(/[\r\n\t]/g, " ")
        .replace(/(?:\d[\s-]*){7,}/g, "…")
        .trim()
        .slice(0, 32)
    : "";
export async function birthdayAnswer(input, tools, prior) {
  const request = parse(input, prior);
  if (!request) return;
  if (!tools?.can("plans:read"))
    return { text: "请使用有数据概览读取权限的运营账号查询生日。" };
  if (
    /发送|发给|祝福|写一|文案|导出|下载|提醒|怎么|如何|哪个页面|入口|在哪|打开|登记|修改|设置|删除|关怀记录|出生|年龄|农历|公历/.test(
      input
    )
  )
    return {
      text: "可在数据概览的「运营日程」中查看生日关怀。小塾可以查生日，没有发送消息或修改记录。",
      path: "/operations/data-overview",
      follow: examples
    };
  if (request.name && !/(分中心|中心|指导团|塾|班|组)$/.test(request.name))
    return hint;
  try {
    const range = dates(tools.today, request.when);
    if (!range) return hint;
    const [start, end] = range;
    const scope = await resolveScope(request, tools);
    if (!scope)
      return {
        text: "无法确认唯一的分中心或班级，请用授权范围内的组织全称。没有扩大查询范围。",
        follow: ["当前授权范围今天生日有哪些"]
      };
    const months = [...new Set([start.slice(0, 7), end.slice(0, 7)])];
    const seen = new Set(),
      rows = [];
    for (const period of months) {
      const [year, month] = period.split("-").map(Number);
      const data = await tools.birthdays(year, month);
      if (data?.period !== period || !Array.isArray(data.birthday_members))
        throw Error("period");
      for (const r of data.birthday_members) {
        if (
          !r.due_date?.startsWith(period + "-") ||
          !Number.isSafeInteger(r.member_id) ||
          !safeLabel(r.name)
        )
          throw Error("row");
        if (
          r.due_date < start ||
          r.due_date > end ||
          !scope.accept(r) ||
          seen.has(r.member_id)
        )
          continue;
        seen.add(r.member_id);
        if (request.countOnly) continue;
        const detail = [r.org_name, r.class_name]
          .map(safeLabel)
          .filter(Boolean)
          .join(" · ");
        rows.push(
          (start === end ? "" : r.due_date.slice(5) + " ") +
            safeLabel(r.name) +
            (detail ? "（" + detail + "）" : "")
        );
      }
    }
    const { when, countOnly } = request;
    const page = Math.min(
      request.page,
      Math.max(0, Math.ceil(rows.length / pageSize) - 1)
    );
    const label =
      when +
      (when.includes("号") || (when.includes("日") && when.includes("月"))
        ? ""
        : "（" +
          start.slice(5) +
          (start === end ? "" : " 至 " + end.slice(5)) +
          "）");
    const lines = rows.slice(page * pageSize, (page + 1) * pageSize);
    const follow = [];
    if (page > 0) follow.push("上一页");
    if ((page + 1) * pageSize < rows.length) follow.push("下一页");
    if (countOnly && seen.size) follow.push("查看名单");
    follow.push(
      when === "明天" ? "今天呢？" : "明天呢？",
      when === "本周" ? "下周呢？" : "本周呢？"
    );
    return {
      source: "生日关怀 · " + scope.label,
      text: [
        label +
          (seen.size
            ? "有 " + seen.size + " 位在册学长过生日。"
            : "没有查到在册学长的生日。"),
        ...lines,
        rows.length > pageSize
          ? "第 " +
            (page + 1) +
            " / " +
            Math.ceil(rows.length / pageSize) +
            " 页"
          : ""
      ]
        .filter(Boolean)
        .join("\n"),
      follow,
      birthdayContext: { when, id: scope.id, all: !scope.id, page, countOnly },
      path: "/operations/data-overview"
    };
  } catch {
    return {
      text: "暂时无法核实生日名单，请检查登录状态和权限，或稍后重试。",
      path: "/operations/data-overview"
    };
  }
}
