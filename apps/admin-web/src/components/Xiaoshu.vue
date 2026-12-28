<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { usePermissionStore } from "@/store/modules/permission";
import { useUserStore } from "@/store/modules/user";
import {
  getMemberOrgCatalog,
  getMembers,
  type MemberListParams
} from "@/api/seiwajyuku";
import { menuActions } from "@/utils/xiaoshu.mjs";
import { businessTools } from "@/api/xiaoshu-business";
import { businessQuestions } from "@/utils/xiaoshu-business.mjs";
import { operationRequest } from "@/utils/xiaoshu-operations.mjs";
import { respond } from "@/utils/xiaoshu-agent.mjs";
import { preferences } from "@/utils/xiaoshu-memory.mjs";
import { searchPublic } from "@/utils/xiaoshu-web.mjs";
import { chinaDate } from "@/utils/business-date";
import { getCreditLedgerOverview } from "@/api/learning-credits";
import {
  getOperationsSnapshot,
  getAttendanceActivityRows,
  getRenewalOverview
} from "@/api/seiwajyuku";
import { getCurrentUser } from "@/api/user";
import { http } from "@/utils/http";

const route = useRoute();
const router = useRouter();
const user = useUserStore();
const menu = usePermissionStore();
const actions = computed(() =>
  user.username &&
  route.path !== "/login" &&
  !route.matched.some(r => r.meta.public)
    ? menuActions(menu.wholeMenus, user.permissions)
    : []
);
const signed = computed(() =>
  Boolean(
    user.username &&
    route.path !== "/login" &&
    !route.matched.some(r => r.meta.public)
  )
);
const current = computed(() => actions.value.find(a => a.path === route.path));
const suggestions = computed(() => {
  const related = actions.value.filter(a => a.path !== route.path && a.tip);
  const local = current.value?.tip ? ["这页怎么用？"] : [];
  if (signed.value && current.value) {
    const [example] = businessQuestions(
      actions.value,
      { can: (permission: string) => user.permissions.includes(permission) },
      current.value.path
    );
    if (example) local.push(example);
  }
  if (signed.value && user.permissions.includes("plans:read"))
    local.push("今天生日有哪些");
  if (current.value?.path === "/operations/members") {
    return [
      ...local,
      "当前授权范围在册多少人？",
      "按分中心查人数",
      "按班级查人数"
    ];
  }
  return [
    ...local,
    ...related.slice(0, 2).map(a => "打开" + a.title),
    "入塾费用多少？",
    "发我申请码"
  ];
});
type Turn = {
  source?: string;
  search?: string;
  topic?: string;
  metricContext?: { kind: string; name?: string; all?: boolean };
  links?: Array<{
    source: string;
    title: string;
    url: string;
    excerpt: string;
  }>;
  more?: string;
  businessContext?: Record<string, unknown>;
  birthdayContext?: {
    when: string;
    id?: string;
    all: boolean;
    page: number;
    countOnly: boolean;
  };
  countContext?: { id: string | null; status: string };
  question: string;
  text: string;
  image?: string;
  path?: string;
  choices?: string[];
  follow?: string[];
};
const turns = ref<Turn[]>([]);
const pending = ref<{ proof: string; code: string }>();
const canOperate = computed(() =>
  ["members:manage", "followups:manage", "enrollment:review"].some(p =>
    user.permissions.includes(p)
  )
);
const visible = ref(false),
  busy = ref(false),
  draft = ref("");
const input = ref<HTMLInputElement>(),
  trigger = ref<HTMLButtonElement>(),
  history = ref<HTMLElement>();
const left = ref(false),
  top = ref(72);
let start,
  moved = false,
  epoch = 0;
function startDrag(e: PointerEvent) {
  if (e.button !== 0) return;
  moved = false;
  start = [e.clientX, e.clientY];
  trigger.value?.setPointerCapture(e.pointerId);
}
function drag(e: PointerEvent) {
  if (!start || !trigger.value?.hasPointerCapture(e.pointerId)) return;
  if (
    Math.abs(start[0] - e.clientX) + Math.abs(start[1] - e.clientY) < 7 &&
    !moved
  )
    return;
  moved = true;
  left.value = e.clientX < window.innerWidth / 2;
  top.value = (100 * e.clientY) / window.innerHeight;
}
function toggle(event?: MouseEvent) {
  if (event?.detail && moved) {
    moved = false;
    return;
  }
  visible.value = !visible.value;
  nextTick(() => {
    (visible.value ? input : trigger).value?.focus({ preventScroll: true });
    scrollEnd();
  });
}
function scrollEnd() {
  if (history.value) history.value.scrollTop = history.value.scrollHeight;
}
let connection: AbortController | undefined;
function clear() {
  connection?.abort();
  epoch++;
  turns.value = [];
  pending.value = undefined;
  draft.value = "";
  busy.value = false;
}
watch(
  [() => route.fullPath, () => user.username, () => user.permissions.join("|")],
  () => {
    clear();
    visible.value = false;
  }
);
function destinations(turn: Turn) {
  return actions.value.filter(
    a => a.path === turn.path || turn.choices?.includes(a.path)
  );
}
function visit(path: string) {
  if (!actions.value.some(a => a.path === path)) return;
  if (path === route.path) toggle();
  else router.push(path);
}
async function load(resource: string) {
  const base = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
  const response = await fetch(base + "/api/v1/knowledge/" + resource, {
    credentials: "omit",
    referrerPolicy: "no-referrer",
    signal: AbortSignal.timeout(12000)
  });
  if (!response.ok) throw Error();
  const result = await response.json();
  if (!result.success) throw Error();
  return result.data;
}
function beginSearch() {
  if (busy.value) return;
  if (!draft.value.startsWith("联网查")) draft.value = "联网查 " + draft.value;
  nextTick(() => input.value?.focus());
}
async function confirmSearch(turn: Turn) {
  if (
    !signed.value ||
    busy.value ||
    !turn.search ||
    turns.value.at(-1) !== turn
  )
    return;
  const keyword = turn.search;
  const ticket = ++epoch;
  const controller = new AbortController();
  connection = controller;
  const timer = setTimeout(() => controller.abort(), 10000);
  busy.value = true;
  turn.search = undefined;
  turn.source = "联网查询";
  turn.text = "正在查找公开来源…";
  try {
    const result = await searchPublic(keyword, controller.signal);
    if (ticket === epoch) {
      Object.assign(turn, result);
      nextTick(() =>
        history.value
          ?.querySelector("article:last-child")
          ?.scrollIntoView({ block: "nearest" })
      );
    }
  } catch {
    if (ticket === epoch) turn.text = "没有取得结果，请检查网络后重试。";
  } finally {
    clearTimeout(timer);
    if (ticket === epoch) {
      busy.value = false;
      connection = undefined;
    }
  }
}
async function ask(value: string) {
  const question = value.trim().slice(0, 120);
  if (busy.value || !question) return;
  const ticket = ++epoch;
  busy.value = true;
  draft.value = "";
  const label =
    /[0-9]{4}|密码|电话|手机|验证码|身份证|@|https?:|(?:\d[- ()]*){7}/i.test(
      question
    )
      ? "已隐藏问题"
      : question;
  const previous = turns.value.at(-1);
  turns.value = [
    ...turns.value.slice(-9),
    { question: label, text: "正在查找…" }
  ];
  nextTick(scrollEnd);
  const operation = operationRequest(question, pending.value);
  pending.value = undefined;
  let result;
  try {
    if (operation) {
      if (!signed.value) {
        result = { text: "请登录运营后台办理。" };
      } else if (/[0-9]{11}|密码|验证码|身份证/.test(question)) {
        result = { text: "请用姓名或学员ID办理，勿发送敏感资料。" };
      } else {
        const me = await getCurrentUser();
        if (
          !me.success ||
          me.data.username !== user.username ||
          ticket !== epoch
        )
          throw Error();
        const { data } = await http.request<{
          data: { text: string; proof?: string; code?: string };
        }>("post", "/api/v1/assistant/operations", {
          data: operation,
          timeout: 60000
        });
        if (ticket !== epoch) return;
        if (data.proof && data.code)
          pending.value = { proof: data.proof, code: data.code };
        result = {
          source: pending.value ? "办理预览 · 5 分钟内有效" : "业务办理",
          text: data.text
        };
      }
    } else {
      const access =
        signed.value && user.permissions.includes("members:read")
          ? {
              async catalog() {
                const res = await getMemberOrgCatalog();
                if (!res.success || ticket !== epoch) throw Error();
                return res.data;
              },
              async count(params: MemberListParams) {
                if (ticket !== epoch) throw Error();
                // The roster endpoint requires pagination. Project the smallest page to a scalar immediately.
                const { success, data } = await getMembers({
                  ...params,
                  page: 1,
                  page_size: 1
                });
                if (
                  !success ||
                  data.scope?.keyword ||
                  [
                    "status",
                    "shuku_org_unit_id",
                    "management_org_unit_id",
                    "class_org_unit_id",
                    "group_org_unit_id"
                  ].some(
                    key => (data.scope?.[key] ?? undefined) !== params[key]
                  )
                )
                  throw Error();
                return params.status === "ACTIVE"
                  ? data.summary.active_count
                  : data.pagination.total;
              }
            }
          : undefined;
      const tools = signed.value
        ? {
            business: businessTools(() => signed.value && ticket === epoch),
            today: chinaDate(),
            can: (p: string) => user.permissions.includes(p),
            catalog: access?.catalog,
            async memory() {
              const me = await getCurrentUser();
              if (
                !me.success ||
                me.data.username !== user.username ||
                ticket !== epoch
              )
                throw Error();
              const store = preferences(window.localStorage, me.data.id);
              return {
                ...store,
                change: (patch: unknown) => {
                  if (ticket !== epoch) throw Error();
                  store.change(patch);
                }
              };
            },
            async explain(data: {
              topic: string;
              task: string;
              style: string;
            }) {
              if (ticket !== epoch) throw Error();
              const res = await http.request<{ data: { answer: string } }>(
                "post",
                "/api/v1/knowledge/explain",
                { data, timeout: 21000 }
              );
              return res.data.answer;
            },
            async birthdays(year: number, month: number) {
              if (ticket !== epoch) throw Error();
              const { success, data } = await getOperationsSnapshot({
                year,
                month,
                birthday_month: month
              });
              if (!success || ticket !== epoch) throw Error();
              return {
                period: data.period,
                birthday_members: data.birthday_members
              };
            },
            async brief(year: number, month: number) {
              if (ticket !== epoch) throw Error();
              return (
                await http.request<{ data: unknown }>(
                  "get",
                  "/api/v1/knowledge/operations-brief",
                  { params: { year, month } }
                )
              ).data;
            },
            async credits() {
              if (ticket !== epoch) throw Error();
              return (await getCreditLedgerOverview()).data;
            },
            async sessions(ym: string) {
              if (ticket !== epoch) throw Error();
              return (await getAttendanceActivityRows(ym)).data;
            },
            async renewals(year: number) {
              if (ticket !== epoch) throw Error();
              return (await getRenewalOverview(year)).data;
            }
          }
        : undefined;
      result = await respond(question, {
        actions: actions.value,
        current: current.value,
        load,
        access,
        tools,
        previous
      });
    }
  } catch (err) {
    const status = (err as { response?: { status?: number } }).response?.status;
    result = {
      text: operation
        ? status === 403
          ? "没有当前操作权限或超出授权范围。"
          : "未能确认办理结果，请先在业务页面核对。"
        : "暂时无法读取公开资料。请稍后重试，仍可在这里查找功能入口。"
    };
  }
  if (ticket !== epoch) return;
  turns.value[turns.value.length - 1] = { question: label, ...result };
  busy.value = false;
  nextTick(() => {
    scrollEnd();
    if (visible.value) input.value?.focus({ preventScroll: true });
  });
}
</script>

<template>
  <aside
    class="shu"
    :class="{ left }"
    aria-label="问小塾"
    @keydown.esc.stop="visible && toggle()"
  >
    <button
      v-show="!visible"
      ref="trigger"
      class="dock"
      :style="{ top: 'clamp(12px, ' + top + 'vh, calc(100dvh - 88px))' }"
      title="问小塾 · 拖动可移到另一侧"
      @pointerdown="startDrag"
      @pointermove="drag"
      @lostpointercapture="start = null"
      @click="toggle"
    >
      <span class="bot" aria-hidden="true"><i></i></span>问小塾
    </button>
    <section v-if="visible" role="dialog" aria-label="问小塾">
      <header>
        <span class="bot" aria-hidden="true"><i></i></span
        ><strong>问小塾</strong>
        <button v-if="turns.length" @click="clear">清空对话</button
        ><button @click="toggle()">收起</button>
      </header>
      <div ref="history" class="history" aria-live="polite">
        <div v-if="!turns.length" class="welcome">
          <small>{{
            current ? "当前页面 · " + current.title : "学长服务"
          }}</small>
          <h2>有什么可以帮您？</h2>
          <button v-for="q in suggestions" :key="q" @click="ask(q)">
            {{ q }} <span>›</span>
          </button>
        </div>
        <article v-for="(t, i) in turns" :key="i">
          <p class="mine">{{ t.question }}</p>
          <div class="reply">
            <small v-if="t.source" class="source">{{ t.source }}</small>
            {{ t.text }}
            <button
              v-if="t.search && i === turns.length - 1"
              :disabled="busy"
              @click="confirmSearch(t)"
            >
              确认联网查询 ›
            </button>
            <a
              class="citation"
              v-for="entry in t.links"
              :key="entry.url"
              :href="entry.url"
              target="_blank"
              rel="noopener noreferrer"
            >
              <small>{{ entry.source }} ↗</small
              ><strong>{{ entry.title }}</strong>
              <span>{{ entry.excerpt }}</span>
            </a>
            <a
              class="citation"
              v-if="t.more"
              :href="t.more"
              target="_blank"
              rel="noopener noreferrer"
              >在必应搜索更多网页 ↗</a
            >
            <img
              v-if="t.image"
              :src="t.image"
              alt="通用入塾申请码"
              @load="scrollEnd"
            />
            <button
              v-for="a in destinations(t)"
              :key="a.path"
              @click="visit(a.path)"
            >
              {{ route.path === a.path ? "返回当前页" : "打开" + a.title }} ›
            </button>
          </div>
          <template v-if="i === turns.length - 1">
            <template v-if="pending">
              <button class="follow" :disabled="busy" @click="ask('确认办理')">
                确认办理
              </button>
              <button class="follow" :disabled="busy" @click="ask('取消办理')">
                取消办理
              </button>
            </template>
            <button
              v-for="q in t.follow"
              :key="q"
              class="follow"
              @click="ask(q)"
            >
              {{ q }}
            </button>
          </template>
        </article>
      </div>
      <footer>
        <div v-if="signed" class="tool-row">
          <button :disabled="busy" @click="ask('查业务')">查业务</button>
          <button v-if="canOperate" :disabled="busy" @click="ask('办理帮助')">
            办业务
          </button>
          <button :disabled="busy" @click="beginSearch">联网查询</button>
          <button :disabled="busy" @click="ask('查看记忆')">个人记忆</button>
          <button :disabled="busy" @click="ask('运营统计')">运营统计</button>
        </div>
        <form @submit.prevent="ask(draft)">
          <input
            ref="input"
            v-model="draft"
            aria-label="输入问题"
            autocomplete="off"
            maxlength="120"
            :placeholder="
              signed
                ? '问业务，或试试「什么是 PDCA」'
                : '问问题，或查找功能入口'
            "
          /><button :disabled="busy || !draft.trim()">发送</button>
        </form>
        <small>换页清空对话 · 仅按要求记住偏好</small>
      </footer>
    </section>
  </aside>
</template>

<style scoped>
.shu {
  color: #43282c;
  font:
    14px/1.6 system-ui,
    sans-serif;
  --red: #802638;
}
.shu button {
  cursor: pointer;
  background: none;
  color: var(--red);
  font: inherit;
  padding: 5px 8px;
  border: 0;
}
.shu button:focus-visible {
  outline: 2px solid #ab5663;
}
.shu button:hover {
  color: #b24b39;
}
.shu .dock,
.shu section {
  position: fixed;
  z-index: 1800;
  right: 16px;
  background: #fffaf4;
  border: 1px solid #edd8c9;
  box-shadow: 0 6px 24px #52152822;
}
.shu.left .dock,
.shu.left section {
  left: 16px;
  right: auto;
}
.shu .dock {
  display: grid;
  justify-items: center;
  gap: 3px;
  padding: 8px 10px 5px;
  border-radius: 23px 23px 17px 17px;
  font-size: 13px;
  font-weight: 650;
  user-select: none;
  touch-action: none;
}
.bot {
  position: relative;
  display: block;
  width: 39px;
  height: 33px;
  background: linear-gradient(150deg, #b64850, #751a31);
  box-shadow: inset 0 -3px #67132a;
  border-radius: 17px 17px 13px 13px;
}
.bot::after {
  content: "✦";
  position: absolute;
  right: -6px;
  top: -10px;
  font-size: 19px;
  color: #e59e30;
}
.bot i {
  position: absolute;
  inset: 7px 5px 8px;
  background: #ffedcd;
  border-radius: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
}
.bot i::before,
.bot i::after {
  content: "";
  width: 3px;
  height: 7px;
  border-radius: 4px;
  background: #652334;
  animation: blink 5s infinite;
}
@keyframes blink {
  0%,
  92%,
  97%,
  100% {
    transform: scaleY(1);
  }
  95% {
    transform: scaleY(0.12);
  }
}
@media (prefers-reduced-motion: reduce) {
  .bot i::before,
  .bot i::after {
    animation: none;
  }
}
.shu section {
  display: flex;
  flex-direction: column;
  width: min(385px, calc(100vw - 32px));
  height: min(650px, calc(100dvh - 48px));
  bottom: 20px;
  border-radius: 22px;
  overflow: hidden;
  box-shadow: 0 16px 60px #3e122431;
}
header,
form {
  display: flex;
  align-items: center;
}
header,
footer {
  background: white;
  padding: 14px 16px;
}
header strong {
  margin: 0 auto 0 12px;
  color: var(--red);
  font-size: 18px;
}
.history {
  flex: 1;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 22px 18px;
  background: linear-gradient(#faece4, #fbf7f3 55%);
}
.welcome small {
  color: #945934;
  font-size: 13px;
}
.welcome h2 {
  font-size: 22px;
  font-weight: 650;
  margin: 6px 0 18px;
  color: #671d2a;
}
.welcome button,
.reply button {
  display: flex;
  justify-content: space-between;
  width: 100%;
  padding: 12px 15px;
  background: white;
  border-radius: 12px;
  margin-top: 6px;
}
.welcome button:hover,
.reply button:hover {
  background: #fff3e7;
}
.mine,
.reply {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  width: fit-content;
  max-width: 91%;
  padding: 10px 14px;
  margin: 0 0 14px;
  border-radius: 4px 15px 15px;
  background: white;
}
.mine {
  background: var(--red);
  margin-left: auto;
  color: white;
  border-radius: 15px 4px 15px 15px;
}
.reply .source {
  display: block;
  color: #895438;
  margin-bottom: 5px;
}
.reply img {
  display: block;
  width: min(210px, 100%);
  margin: 12px auto;
}
.reply button,
.shu .follow {
  background: #f6e7e2;
  font-weight: 550;
}
.shu .follow {
  margin: 0 8px 8px 0;
  border-radius: 14px;
  font-size: 13px;
}
form {
  padding: 6px;
  border: 1px solid #e6d6cf;
  border-radius: 13px;
  background: #fdfaf7;
}
form:focus-within {
  border-color: var(--red);
}
form input {
  flex: 1;
  min-width: 0;
  background: none;
  border: none;
  outline: none;
  padding: 7px;
  color: #43282c;
  font-size: 16px;
}
.shu form button {
  background: var(--red);
  color: white;
  border-radius: 9px;
  padding: 7px 15px;
}
form button:disabled {
  opacity: 0.5;
  cursor: default;
}
footer small {
  display: block;
  text-align: center;
  color: #826d69;
  margin-top: 8px;
}
.tool-row {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.tool-row button {
  flex: 1 0 58px;
  font-size: 13px;
  border-radius: 18px;
  background: #faf0e9;
  padding: 5px 0;
  white-space: nowrap;
}
.shu .tool-row button:disabled {
  opacity: 0.6;
  cursor: wait;
}
.citation {
  display: block;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid #efded4;
  color: #762638;
  text-decoration: none;
}
.citation strong,
.citation span {
  display: block;
}
.citation span {
  font-size: 13px;
  color: #644d49;
  line-height: 1.6;
}
.citation:hover strong {
  text-decoration: underline;
}
</style>
