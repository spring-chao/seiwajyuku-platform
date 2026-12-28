import { businessAnswer } from "./xiaoshu-business.mjs";
import { birthdayAnswer } from "./xiaoshu-birthday.mjs";
import { answer } from "./xiaoshu.mjs";
import { metricAnswer } from "./xiaoshu-metrics.mjs";
import { memoryIntent, memoryAnswer } from "./xiaoshu-memory.mjs";
import { searchRequest } from "./xiaoshu-web.mjs";
import { concepts } from "./xiaoshu-concepts.mjs";

export function lesson(question, prior) {
  const q = question.replace(/[\s！？?。，,]/g, "").toUpperCase();
  const task = /例子|举例|案例/.test(q)
    ? "example"
    : /提纲|议程/.test(q)
      ? "outline"
      : /计划|步骤|落地|怎么做|实践|怎么用|运用/.test(q)
        ? "plan"
        : "explain";
  if (
    prior &&
    /^(再|请|换|来|给我|给|举|讲|说|那|具体|展开|一个|个){0,6}(例子|举例|案例|提纲|怎么落地|怎么用|怎么做|给个例子|列出步骤|详细讲讲)(呢|吧)?$/.test(
      q
    )
  )
    return { topic: prior, task };
  const topic = concepts
    .filter(t => q.includes(t))
    .sort((a, b) => b.length - a.length)[0];
  if (
    !topic ||
    /知识库管理|上传|人数|目前|在册|数据|这个页面|打开|在哪|入口|查询|名单|学员|手机|我们|当前|上月|本月|最新|年报/.test(
      q
    )
  )
    return;
  const rest = q
    .replace(topic, "")
    .replace(
      /小塾|讲解|请问|请|能不能|一下|能|帮我|给我|解释|什么是|是什么|什么意思|介绍|讲讲|说说|怎么用|怎么做|举个例子|举例|例子|怎么实践|如何|落地|什么|给个|一个|的|怎么|做|写|一份|案例|提纲|步骤|计划|通俗|详细|简单|简短|展开|学习|呢|呀|吧|吗/g,
      ""
    );
  if (rest || (topic === "知识库" && q === topic)) return;
  return { topic, task };
}

export async function respond(
  input,
  { actions, current, load, access, tools, previous }
) {
  const sensitive =
    /电话|姓名|手机|验证码|联系方式|密码|身份证|@|https?:|(?:\d[- ()]*){7}/i.test(
      input
    );
  const birthdayList =
    /生日|寿星/.test(input) ||
    (previous?.birthdayContext && input === "查看名单");
  if (sensitive || (input.includes("名单") && !birthdayList))
    return {
      text: "请在业务页面核对个人资料。没有联网检索，也没有保存这条消息。"
    };
  const search = searchRequest(input);
  if (search)
    return tools ? search : { text: "请登录运营账号后使用联网查询。" };
  if (memoryIntent(input)) {
    if (!tools) return { text: "请登录后管理这台设备上的个人记忆。" };
    try {
      return await memoryAnswer(input, await tools.memory(), access?.catalog);
    } catch {
      return {
        text: "暂时不能读写本机偏好或核实组织，请检查登录状态、权限和浏览器存储设置。"
      };
    }
  }
  const birthday = await birthdayAnswer(
    input,
    tools,
    previous?.birthdayContext
  );
  if (birthday) return birthday;
  if (tools && /^运营统计[？?]?$/.test(input))
    return {
      text: "可以按业务口径分别查询，未指定月份时，续费默认今年，活动和新增默认本月。",
      follow: [
        ...(tools.can("plans:read") ? ["今天生日有哪些"] : []),
        "本月续费率",
        "本月活动签到率",
        "班会出勤率",
        "学分统计",
        "本月新增学员",
        "异常分析"
      ]
    };
  const business = await businessAnswer(input, {
    actions,
    current,
    tools,
    previous
  });
  if (business) return business;
  const prompt = lesson(input, previous?.topic);
  let prefs = {};
  if (
    tools &&
    (prompt ||
      /在册|人数|总数|多少|几人|几位|几名|几个|流失|暂停|授权范围|续费|签到率|学分统计|参会率|出勤率|出席率|到课率|到场率|增长|新增|异常|呢/.test(
        input
      ))
  ) {
    try {
      prefs = (await tools.memory()).read();
    } catch {
      /* A restricted browser may disable device storage. */
    }
  }
  if (prompt && tools) {
    const style = /详细|展开/.test(input)
      ? "detail"
      : /简单|简短/.test(input)
        ? "brief"
        : prefs.style || "brief";
    try {
      const text = await tools.explain({ ...prompt, style });
      if (!text) throw Error();
      return {
        text,
        source: "DeepSeek · 通用讲解，未联网",
        topic: prompt.topic,
        follow: ["再举个例子", "怎么落地？", "联网查 " + prompt.topic]
      };
    } catch (error) {
      return {
        text:
          error?.response?.status === 429
            ? "首轮模型额度已用完。仍可以查公开资料或运营数据。"
            : "暂时无法使用套餐模型。可以改查公开资料。",
        follow: ["联网查 " + prompt.topic]
      };
    }
  }
  try {
    const metric = await metricAnswer(
      input,
      tools && { ...tools, style: prefs.style, defaultOrg: prefs.org },
      previous?.metricContext
    );
    if (metric) return metric;
  } catch {
    return { text: "未能核实统计数据，请检查授权或稍后重试。" };
  }
  const result = await answer(
    input,
    actions,
    current,
    load,
    access && { ...access, defaultOrg: prefs.org },
    previous?.countContext
  );
  if (tools && result.text?.startsWith("我还没找到准确答案")) {
    return {
      text: "还没有匹配到这个问题。点「查业务」看看可查的事项，查公开资料请说“联网查”加关键词。",
      follow: ["查业务", "运营统计", "联网查询"]
    };
  }
  return result;
}
