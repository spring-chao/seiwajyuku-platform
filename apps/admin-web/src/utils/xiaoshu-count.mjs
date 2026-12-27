// Resolve names against the signed-in user's current member catalog on every turn.
// Only the organization identifier and status survive for a follow-up.
const fields = {
  ROOT: "shuku_org_unit_id",
  REGIONAL_CENTER: "management_org_unit_id",
  OPERATING_UNIT: "management_org_unit_id",
  CLASS: "class_org_unit_id",
  SPECIAL_COHORT: "class_org_unit_id",
  GROUP: "group_org_unit_id"
};
const statuses = {
  ACTIVE: "在册",
  INACTIVE: "流失",
  SUSPENDED: "暂停",
  ALL: "全部状态"
};
const compact = s => s.replace(/[\s，。？！?!、,：:]/g, "");
const strip = s =>
  s
    .replace(
      /^(?:小塾|你好|能不能|能否|可以|能|麻烦你?|请问|请|帮我|给我|我想知道|我想|查询一下|查询下|查一下|查一查|查查|查询|统计一下|统计下|统计|查下|查|看看|看一下|看下|告诉我|那|换成|再看|再查|再)+/,
      ""
    )
    .replace(/(?:呢|啊|吗|呀|吧|呗|嘛|了)+$/, "");

function parse(input, previous) {
  const q = strip(compact(input));
  if (/^按(分中心|班级)查人数$/.test(q))
    return { choose: q.includes("分中心") ? "REGIONAL_CENTER" : "CLASS" };
  if (
    /费用|收费|多少钱|会费|学费|申请码|怎么办|怎么用|入口|怎么进|怎么查/.test(q)
  )
    return;
  const matches = Object.keys(statuses).filter(key =>
    q.includes(statuses[key])
  );
  const isFollow =
    previous &&
    /呢[？?。 ]*$|^(那|换成|再查|再看)/.test(input) &&
    !/服务指南|怎么|如何|打开|资料|问题|小塾|知识库|哪儿|哪里|为什么/.test(q);
  const number =
    /人数|总数|几位|几人|多少(?:名|位|人|个|学员|学长|成员)|多少$|有几名|有几个/;
  const topic = /在册|流失|暂停|学员|成员|学长|分中心|指导团|班|组|塾|授权范围/;
  if (
    !(
      number.test(q) &&
      (topic.test(q) || /多少人|几人|几位|人数|总数/.test(q))
    ) &&
    !(isFollow && q && q.length <= 30) &&
    !(matches.length && previous)
  )
    return;
  if (
    /签到|参加|报名|入塾申请|入塾人数|续费|新增|生日|出席|参会|缺席|到场|活动|学分|课程|学习会|多少个班|多少个小组/.test(
      q
    )
  )
    return {
      error:
        "我目前可以查学员人数。请说明组织和学员状态，例如“昆山分中心在册多少人”。"
    };
  if (/去年|上月|上个月|昨天|截至|本月|今年|同期|历史|\d{4}年/.test(q))
    return {
      error:
        "学员管理提供的是当前人数，不能据此推算历史人数。请改问当前在册人数。"
    };
  if (matches.length > 1 || /不在册|非在册|未在册|不含|除去|排除/.test(q))
    return {
      error: "请一次选择一种状态，可以问在册、流失、暂停或全部状态人数。"
    };
  const status = matches[0] || (isFollow && previous.status) || "ACTIVE";
  const name = q
    .replace(/当前授权范围|我的授权范围/g, "授权范围")
    .replace(
      /(?:现在|目前|当前|今天|总共有|总的|一共|总共|合计|共有|总计|现有|在册|流失|暂停|全部状态|学员|学长|成员|人数|总数|多少(?:个|名|位)?人?|几(?:个|人|位|名))/g,
      ""
    )
    .replace(/^[的有]+|[的有是为人共]+$/g, "");
  if (!name && previous && !/授权范围/.test(q))
    return { id: previous.id, status };
  if (name === "授权范围" || name === "全平台" || !name)
    return { id: null, status };
  return { name, status };
}

export function catalogRows(catalog) {
  if (!Array.isArray(catalog?.units)) throw Error("catalog");
  const byId = new Map(catalog.units.map(row => [row.id, row]));
  return catalog.units
    .filter(row => row.id && row.name && Object.hasOwn(fields, row.unit_type))
    .map(row => {
      const parents = [];
      const seen = new Set([row.id]);
      let parent = byId.get(row.parent_id);
      while (parent && !seen.has(parent.id)) {
        parents.unshift(parent.name);
        seen.add(parent.id);
        parent = byId.get(parent.parent_id);
      }
      const name = compact(row.name);
      const aliases = new Set([name]);
      if (row.unit_type === "REGIONAL_CENTER") {
        const short = name.replace(/分中心$/, "");
        if (short.length >= 2)
          [short, short + "中心", short + "分中心"].forEach(alias =>
            aliases.add(alias)
          );
      }
      if (row.unit_type === "ROOT" && name.endsWith("塾") && name.length > 2)
        aliases.add(name.slice(0, -1));
      const prefixes = [
        "",
        ...parents.map(compact),
        ...parents.map((_, i) => compact(parents.slice(i).join("")))
      ];
      return {
        row,
        label: [...parents, row.name].join(" · "),
        names: prefixes.flatMap(prefix =>
          [...aliases].map(alias => prefix + alias)
        )
      };
    });
}

const denied = {
  text: "当前账号没有此范围的学员查询权限，请登录有学员管理权限的账号后再试。"
};
export async function countAnswer(input, actions, access, previous) {
  const request = parse(input, previous);
  if (!request) return;
  if (request.error) return { text: request.error };
  if (!access || !actions.some(a => a.path === "/operations/members"))
    return denied;
  const { status } = request;
  if (
    request.id === null &&
    !previous &&
    access.defaultOrg &&
    !/授权范围|全平台/.test(input)
  )
    request.id = access.defaultOrg;
  try {
    let label = "当前授权范围",
      id = null;
    const params = { status };
    if (request.id !== null) {
      const rows = catalogRows(await access.catalog());
      if (request.choose) {
        const options = rows.filter(
          item => item.row.unit_type === request.choose
        );
        const kind = request.choose === "CLASS" ? "班级" : "分中心";
        if (!options.length)
          return { text: "当前授权范围内没有可选的" + kind + "。" };
        return {
          text: "选择下方" + kind + "，或输入完整名称加“在册多少人”。",
          follow: options
            .slice(0, 5)
            .map(
              item =>
                (options.filter(o => o.row.name === item.row.name).length > 1
                  ? item.label.replaceAll(" · ", "")
                  : item.row.name) + "在册多少人"
            )
        };
      }
      let matches = rows.filter(item =>
        request.id
          ? item.row.id === request.id
          : item.names.includes(request.name)
      );
      const exact = matches.filter(
        item => compact(item.row.name) === request.name
      );
      if (exact.length) matches = exact;
      if (!matches.length)
        return {
          text: "未能在当前授权范围内匹配这个组织。请用学员管理中的塾、分中心、指导团、班级或小组全称，一次查询一个组织。"
        };
      if (matches.length > 1) {
        const choices = [...new Set(matches.map(m => m.label))];
        return {
          text: "有多个同名组织，请补充上级组织后再查。",
          follow: choices
            .filter(
              label => matches.filter(m => m.label === label).length === 1
            )
            .slice(0, 4)
            .map(
              label => label.replaceAll(" · ", "") + statuses[status] + "多少人"
            )
        };
      }
      const item = matches[0];
      id = item.row.id;
      label = item.label;
      params[fields[item.row.unit_type]] = id;
    }
    const value = await access.count(params);
    if (!Number.isSafeInteger(value) || value < 0) throw Error("missing count");
    const text =
      label +
      (id ? "当前" : "内") +
      statuses[status] +
      "学员 " +
      value +
      " 人。";
    return {
      text,
      source: "学员管理 · 按当前账号授权范围统计",
      countContext: { id, status },
      follow: Object.keys(statuses)
        .filter(key => key !== status)
        .map(key => statuses[key] + "呢？")
    };
  } catch (error) {
    if ([401, 403].includes(error?.response?.status)) return denied;
    return {
      text: "暂时无法核实学员人数，请稍后重新查询，或在学员管理中核对。",
      path: "/operations/members"
    };
  }
}
