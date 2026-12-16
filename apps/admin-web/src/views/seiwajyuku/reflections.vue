<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { ElMessage } from "element-plus";
import { http } from "@/utils/http";
import { recognizeReflection, readReflection } from "@/utils/reflection-text";

defineOptions({ name: "ReflectionLibrary" });
type Unit = { id: string; name: string };
type Group = Unit & {
  management_org_unit_id: string | null;
  related_class_ids: string[];
};
type Draft = {
  class_id: string;
  author: string;
  title: string;
  shared_on: string;
  body: string;
  revisit_text: string;
};
type Summary = Omit<Draft, "body" | "revisit_text"> & {
  id: number;
  revisited: number;
  revisit_on: string;
};
type Detail = Draft & { id: number; revision: number; revisit_on: string };
type Result = {
  items: Summary[];
  total: number;
  classes: Group[];
  regions: Unit[];
};
const api = "/api/v1/reflections";
const blank = (): Draft => ({
  class_id: "",
  title: "",
  author: "",
  shared_on: "",
  body: "",
  revisit_text: ""
});
const filters = reactive({
  region_id: "",
  class_id: "",
  year: "",
  keyword: "",
  page: 1,
  revisit: false
});
const catalog = ref<Result>({ items: [], total: 0, classes: [], regions: [] });
const busy = ref(false),
  error = ref(""),
  visible = ref(false),
  editing = ref(false),
  saving = ref(false),
  reading = ref(false);
const original = ref<Detail>(),
  draft = ref<Draft>(blank());
const classes = computed(() =>
  catalog.value.classes.filter(
    c => !filters.region_id || c.management_org_unit_id === filters.region_id
  )
);
const group = (id: string) =>
  catalog.value.classes.find(c => c.related_class_ids.includes(id));
function label(c?: Group) {
  const center = catalog.value.regions.find(
    r => r.id === c?.management_org_unit_id
  );
  return [center?.name, c?.name].filter(Boolean).join(" / ");
}
function reason(e: any) {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (e.response?.status === 422)
    return "请检查日期和内容，移除图片标记、编码及完整手机号";
  return "操作未完成，请检查网络和访问权限后重试";
}
let serial = 0;
async function load(page = 1) {
  const current = ++serial;
  busy.value = true;
  error.value = "";
  filters.page = page;
  try {
    const response = await http.request<{ data: Result }>(
      "post",
      api + "/search",
      { data: { ...filters } }
    );
    if (current === serial) catalog.value = response.data;
  } catch (e) {
    if (current === serial) {
      catalog.value = { items: [], total: 0, classes: [], regions: [] };
      error.value = reason(e);
    }
  } finally {
    if (current === serial) busy.value = false;
  }
}
function changeCenter() {
  filters.class_id = "";
  load();
}
function changeMode() {
  filters.year = "";
  load();
}
function create() {
  original.value = undefined;
  draft.value = { ...blank(), class_id: filters.class_id };
  editing.value = true;
  visible.value = true;
}
async function open(id: number) {
  const current = ++serial;
  busy.value = true;
  try {
    const { data } = await http.request<{ data: Detail }>(
      "get",
      api + "/" + id
    );
    if (current !== serial) return;
    original.value = data;
    const { class_id, title, author, shared_on, body, revisit_text } = data;
    draft.value = {
      class_id: group(class_id)?.id || "",
      title,
      author,
      shared_on,
      body,
      revisit_text
    };
    editing.value = false;
    visible.value = true;
  } catch (e) {
    ElMessage.error(reason(e));
  } finally {
    if (current === serial) busy.value = false;
  }
}
function identify() {
  const fields = recognizeReflection(draft.value.body);
  for (const key of ["author", "title", "shared_on"] as const)
    if (fields[key]) draft.value[key] = fields[key];
  if (!Object.values(fields).some(Boolean))
    ElMessage.info("未找到分享字段，请手动填写");
}
async function read(event: Event) {
  const input = event.target as HTMLInputElement,
    file = input.files?.[0];
  input.value = "";
  if (!file) return;
  reading.value = true;
  try {
    draft.value.body = await readReflection(file);
    identify();
  } catch (e) {
    ElMessage.error((e as Error).message);
  } finally {
    reading.value = false;
  }
}
async function save() {
  const a = draft.value;
  if (
    !a.class_id ||
    !a.shared_on ||
    !a.title.trim() ||
    !a.author.trim() ||
    !a.body.trim()
  )
    return ElMessage.warning("请补全班级、分享日期、分享人、标题和原文");
  const prev = original.value;
  saving.value = true;
  try {
    await http.request(
      prev ? "put" : "post",
      prev ? api + "/" + prev.id : api,
      { data: prev ? { ...a, revision: prev.revision } : { ...a } }
    );
    visible.value = false;
    ElMessage.success("检视已保存");
    if (!prev) {
      filters.region_id = "";
      filters.class_id = a.class_id;
      filters.year = "";
      filters.keyword = "";
      filters.revisit = false;
    }
    await load(prev ? filters.page : 1);
  } catch (e) {
    ElMessage.error(reason(e));
  } finally {
    saving.value = false;
  }
}
function clearDialog() {
  draft.value = blank();
  original.value = undefined;
}
onMounted(() => load());
</script>
<template>
  <main class="library">
    <header class="banner">
      <div>
        <span>活动与学习　/　班级文集</span>
        <h1>优秀检视集</h1>
        <p>回看当时的思考与行动，三年后再读一遍。</p>
      </div>
      <el-button :disabled="!catalog.classes.length || busy" @click="create"
        >＋ 收录检视</el-button
      >
    </header>
    <section class="panel" v-loading="busy">
      <div class="row">
        <el-radio-group v-model="filters.revisit" @change="changeMode">
          <el-radio-button :value="false">检视目录</el-radio-button>
          <el-radio-button :value="true">三年回望</el-radio-button>
        </el-radio-group>
        <span class="hint"
          >{{
            filters.revisit
              ? "按分享满三年的日期排列"
              : "按分享日期从新到旧排列"
          }}
          · 共 {{ catalog.total }} 篇</span
        >
      </div>
      <div class="filters">
        <el-select
          v-model="filters.region_id"
          clearable
          :value-on-clear="''"
          placeholder="全部分中心"
          @change="changeCenter"
        >
          <el-option
            v-for="r in catalog.regions"
            :key="r.id"
            :value="r.id"
            :label="r.name"
          />
        </el-select>
        <el-select
          v-model="filters.class_id"
          filterable
          clearable
          :value-on-clear="''"
          placeholder="全部班级"
          @change="load()"
        >
          <el-option
            v-for="c in classes"
            :key="c.id"
            :label="label(c)"
            :value="c.id"
          />
        </el-select>
        <el-date-picker
          v-model="filters.year"
          type="year"
          value-format="YYYY"
          :value-on-clear="''"
          :placeholder="filters.revisit ? '回望年份' : '分享年份'"
          @change="load()"
        />
        <el-input
          v-model="filters.keyword"
          clearable
          maxlength="80"
          placeholder="分享人、标题或正文"
          @keyup.enter="load()"
          @clear="load()"
        />
        <el-button type="primary" @click="load()">查询</el-button>
      </div>
      <el-alert v-if="error" type="error" :closable="false" :title="error"
        ><el-button link @click="load()">重新加载</el-button></el-alert
      >
      <template v-else>
        <button
          v-for="item in catalog.items"
          :key="item.id"
          class="entry"
          @click="open(item.id)"
        >
          <div>
            <div class="hint">
              {{ label(group(item.class_id)) }}　·　{{ item.author }}
            </div>
            <h3>{{ item.title }}</h3>
          </div>
          <div class="dates">
            <span>分享于 {{ item.shared_on }}</span>
            <span
              >{{ item.revisited ? "已记录回望" : "三年回望" }}　{{
                item.revisit_on
              }}</span
            >
          </div>
        </button>
        <el-empty
          v-if="!busy && !catalog.items.length"
          :description="
            catalog.classes.length
              ? '当前筛选下还没有检视'
              : '当前权限范围内暂无可用班级'
          "
        />
        <el-pagination
          v-if="catalog.total > 20"
          background
          layout="prev,pager,next"
          :page-size="20"
          :total="catalog.total"
          :current-page="filters.page"
          @current-change="load"
        />
      </template>
    </section>
    <el-dialog
      v-model="visible"
      append-to-body
      destroy-on-close
      width="min(760px,94vw)"
      top="5vh"
      :close-on-click-modal="false"
      :close-on-press-escape="!saving && !reading"
      :show-close="!saving && !reading"
      :title="editing ? (original ? '修订检视' : '收录优秀检视') : '检视原文'"
      @closed="clearDialog"
    >
      <template v-if="editing">
        <el-form label-position="top" :disabled="saving || reading">
          <div class="row">
            <label v-if="!original && !draft.body" class="doc"
              >从文档读取文字<input
                type="file"
                hidden
                accept=".txt,.docx"
                @change="read"
            /></label>
            <span class="hint"
              >支持 TXT / DOCX，仅提取文字，不上传文件和图片。</span
            >
            <el-button link type="primary" @click="identify"
              >识别分享字段</el-button
            >
          </div>
          <el-form-item label="检视原文" required>
            <el-input
              v-model="draft.body"
              type="textarea"
              :rows="7"
              maxlength="30000"
              show-word-limit
              placeholder="粘贴一篇群分享，移除无关聊天及联系方式。收录不改变学分。"
            />
          </el-form-item>
          <div class="pair">
            <el-form-item label="分中心 / 班级" required>
              <el-select
                v-model="draft.class_id"
                placeholder="按分享时班级选择"
                filterable
              >
                <el-option
                  v-for="c in catalog.classes"
                  :key="c.id"
                  :label="label(c)"
                  :value="c.id"
                /> </el-select
            ></el-form-item>
            <el-form-item label="分享日期" required>
              <el-date-picker
                v-model="draft.shared_on"
                type="date"
                value-format="YYYY-MM-DD"
                placeholder="原文中的分享日期"
              />
            </el-form-item>
            <el-form-item label="分享人" required
              ><el-input
                v-model="draft.author"
                maxlength="80"
                placeholder="请核对原作者"
            /></el-form-item>
            <el-form-item label="标题" required
              ><el-input
                v-model="draft.title"
                maxlength="200"
                placeholder="文章名称或检视主题"
            /></el-form-item>
          </div>
          <el-form-item v-if="original" label="三年回望 · 回访原文（选填）">
            <el-input
              type="textarea"
              v-model="draft.revisit_text"
              :rows="4"
              maxlength="5000"
              placeholder="记录当年的计划、实际行动和今天的变化"
            />
          </el-form-item>
        </el-form>
      </template>
      <article v-else-if="original" class="reader">
        <h2>{{ original.title }}</h2>
        <p class="hint">
          {{ label(group(original.class_id)) }}　·　{{ original.author }}　·　{{
            original.shared_on
          }}
        </p>
        <p>{{ original.body }}</p>
        <h3>三年回望　{{ original.revisit_on }}</h3>
        <p>{{ original.revisit_text || "尚未收录回访原文" }}</p>
      </article>
      <template #footer>
        <el-button :disabled="saving || reading" @click="visible = false"
          >关闭</el-button
        >
        <el-button
          v-if="editing"
          type="primary"
          :loading="saving"
          :disabled="reading"
          @click="save"
          >确认保存</el-button
        >
        <el-button v-else type="primary" @click="editing = true"
          >修订 / 记录回望</el-button
        >
      </template>
    </el-dialog>
  </main>
</template>
<style scoped>
.library {
  padding: 12px;
  max-width: 1400px;
  margin: auto;
}
.banner,
.row,
.entry {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}
.banner {
  padding: 30px 36px;
  border-radius: 14px;
  background:
    radial-gradient(circle at 84% 120%, #d79b6038 19%, transparent 19.2%),
    linear-gradient(115deg, #662025, #a34c36);
  color: #fff4dd;
}
.banner h1,
.reader h2 {
  font-family: STSong, SimSun, serif;
  font-weight: bold;
  font-size: 30px;
  letter-spacing: 2px;
  margin: 8px 0;
}
.banner span {
  color: #f0cea7;
  letter-spacing: 2px;
  font-size: 13px;
}
.banner .el-button {
  color: #792f26;
  background: #fff6e7;
  border: none;
}
.panel {
  margin-top: 18px;
  background: var(--el-bg-color);
  padding: 24px;
  border-radius: 12px;
}
.filters,
.pair {
  display: grid;
  gap: 12px;
  grid-template-columns: 1fr 1.4fr 0.8fr 1.4fr auto;
  margin: 22px 0;
}
.filters :deep(.el-date-editor) {
  width: 100%;
}
.pair {
  grid-template-columns: 1fr 1fr;
  gap: 0 16px;
  margin: 0;
}
.entry {
  width: 100%;
  padding: 20px 8px;
  border-top: 1px solid var(--el-border-color-lighter);
  text-align: left;
  cursor: pointer;
  background: transparent;
  color: var(--el-text-color-primary);
}
.entry:hover {
  background: var(--el-fill-color-light);
}
.entry > div:first-child {
  flex: 1;
  min-width: 160px;
}
.entry h3 {
  font-size: 17px;
  margin-top: 6px;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.hint,
.dates {
  color: var(--el-text-color-secondary);
  font-size: 14px;
}
.dates {
  text-align: right;
  display: grid;
  gap: 6px;
}
.dates span:last-child,
.doc,
.reader h3 {
  color: #a55535;
}
.doc {
  cursor: pointer;
  font-weight: bold;
}
.reader {
  max-height: 60vh;
  overflow: auto;
  padding: 0 12px;
  overflow-wrap: anywhere;
}
.reader p {
  white-space: pre-wrap;
  line-height: 1.95;
  margin: 14px 0;
  font-size: 16px;
}
.el-form .row {
  margin-bottom: 16px;
  justify-content: flex-start;
}
@media (max-width: 900px) {
  .filters,
  .pair {
    grid-template-columns: minmax(0, 1fr);
  }
  .dates {
    text-align: left;
  }
  .panel,
  .banner {
    padding: 16px;
  }
  .library {
    padding: 4px;
  }
}
</style>
