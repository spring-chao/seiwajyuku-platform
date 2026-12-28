import { catalogRows } from "./xiaoshu-count.mjs";

// Persist only an approved ID and a style enum. Resolve the name and scope again on use.
export function preferences(storage, account) {
  if (!Number.isSafeInteger(account) || account < 1) throw Error("no account");
  const key = "xiaoshu:device:v1:" + account;
  function read() {
    const raw = JSON.parse(storage.getItem(key) || "{}");
    const prefs = {};
    if (typeof raw?.org === "string" && /^[\w-]{1,96}$/.test(raw.org))
      prefs.org = raw.org;
    if (["brief", "detail"].includes(raw?.style)) prefs.style = raw.style;
    return prefs;
  }
  function change(patch) {
    const next = { ...read(), ...patch };
    const data = {};
    if (typeof next.org === "string" && /^[\w-]{1,96}$/.test(next.org))
      data.org = next.org;
    if (["brief", "detail"].includes(next.style)) data.style = next.style;
    if (Object.keys(data).length) storage.setItem(key, JSON.stringify(data));
    else storage.removeItem(key);
  }
  return { read, change, forget: () => storage.removeItem(key) };
}

export const memoryIntent = q =>
  /^(?:请|小塾[，,]?)?(?:帮我)?(?:记住|请记住|记一下|查看记忆|我的记忆|你记得什么|忘记|(?:清除|删除)(?:全部|所有)?(?:记忆|常用组织|回答偏好)|修改记忆|你记住了什么)/.test(
    q
  );
export async function memoryAnswer(input, memory, catalog) {
  const q = input.replace(/[\s,，。！!?？：:]/g, "");
  const source = "个人记忆 · 仅本机当前账号";
  const done = text => ({ source, text, follow: ["查看记忆"] });
  if (!memory) return { text: "请先登录。若已登录，请检查本机存储是否可用。" };
  const prefs = memory.read();
  if (
    /^(?:请|小塾)?(?:帮我)?(?:忘记|删除|清除)(所有记忆|全部记忆|全部|记忆|常用组织|回答偏好)$/.test(
      q
    )
  ) {
    if (q.endsWith("常用组织")) memory.change({ org: undefined });
    else if (q.endsWith("回答偏好")) memory.change({ style: undefined });
    else memory.forget();
    return done("已清除指定的本机记忆。");
  }
  if (/查看记忆|我的记忆|你记得什么|你记住了什么|修改记忆/.test(q)) {
    const lines = [],
      follow = [];
    if (prefs.org) {
      let label;
      try {
        label = catalogRows(await catalog()).find(
          item => item.row.id === prefs.org
        )?.label;
      } catch {}
      lines.push("常用组织 · " + (label || "当前无法核实，请重新设置"));
      follow.push("忘记常用组织");
    }
    if (prefs.style) {
      lines.push(
        "回答偏好 · " +
          (prefs.style === "brief" ? "简短，先给结论" : "详细说明")
      );
      follow.push("忘记回答偏好");
    }
    return {
      source,
      text:
        (lines.join("\n") || "还没有保存偏好。") +
        "\n可以说“记住我常用××分中心”或“记住以后详细回答”。只保存组织和偏好，不保存对话。",
      follow: [
        ...follow,
        prefs.style === "brief" ? "记住详细回答" : "记住简短回答",
        ...(lines.length ? ["清除全部记忆"] : [])
      ]
    };
  }
  const command = q.replace(/^(?:小塾)?(?:请)?(?:帮我)?(?:记住|记一下)/, "");
  const style = /(简短|简洁|先说结论|先给结论|先讲结论|精简)/.test(command)
    ? "brief"
    : /详细|展开说明/.test(command)
      ? "detail"
      : "";
  const match = command.match(
    /^(?:(?:我的?|以后)?(?:主要)?(?:常用组织|默认组织|常用|负责|关注|所在组织|默认)(?:为|是|用)?)?([\u3400-\u9fffA-Za-z0-9·]{2,36}(?:分中心|指导团|塾|班|组))$/
  );
  if (match) {
    const options = catalogRows(await catalog()).filter(o =>
      o.names.includes(match[1])
    );
    if (options.length !== 1)
      return {
        source,
        text: "找不到唯一可用的组织。请用上级组织加全称重新指定，原记忆未改动。"
      };
    const org = options[0];
    if (!/^[\w-]{1,96}$/.test(org.row.id))
      return { source, text: "该组织暂时不能保存。" };
    memory.change({ org: org.row.id });
    return done(
      "已记住常用组织「" +
        org.label +
        "」。未指定范围时，查生日、学员人数、续费率、出勤、活动、班会和学习会优先使用它。说“当前授权范围在册多少人”可查看全部授权范围。"
    );
  }
  if (style && !/组织|分中心|指导团|班级|小组|塾/.test(command)) {
    memory.change({ style });
    return done(
      style === "brief"
        ? "已记住简短回答，先给结论。"
        : "已记住详细回答，补充口径和步骤。"
    );
  }
  return {
    source,
    text: "没有保存这句话。只支持明确指定常用组织或回答偏好。",
    follow: ["查看记忆", "记住先给结论", "记住详细回答"]
  };
}
