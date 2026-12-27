<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  loadCenter,
  saveDraft,
  decide,
  resolveFeedback,
  listFiles,
  archiveFile,
  downloadFile,
  materialClasses,
  shareFile,
  type Listing,
  type Archive,
  type Article,
  type Center,
  type Entry
} from "@/api/knowledge";

defineOptions({ name: "KnowledgeCenter" });
const labels = {
  published: "已发布",
  pending: "待审核",
  draft: "草稿",
  returned: "已退回"
};
const center = ref<Center>();
const files = ref<Archive[]>([]);
const classOptions = ref<{ id: string; name: string }[]>([]);
const materialRow = ref<Archive>();
const listing = ref<Listing>();
const dialog = ref(false);
function prepare(row: Archive) {
  materialRow.value = row;
  listing.value = {
    class_org_unit_id: row.class_org_unit_id || null,
    meeting:
      row.meeting || (row.filename.includes("小组") ? "小组学习会" : "班会"),
    study_year: row.study_year || 1,
    study_month: row.study_month || 1,
    material: row.material || (/\.pptx$/i.test(row.filename) ? "PPT" : "流程")
  };
  dialog.value = true;
}
const selectedFile = ref<Archive>();
const fileInput = ref<HTMLInputElement>();
const original = computed(() =>
  files.value.find(f => f.entry_ids.includes(current.value?.id || ""))
);
function showFile(row?: Archive) {
  selectedFile.value = row;
  keyword.value = "";
  category.value = "";
  tab.value = "all";
}
async function download(row: Archive) {
  try {
    const data = await downloadFile(row.file_id);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(data);
    link.download = row.filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  } catch {
    ElMessage.error("无法下载原件，请核对权限");
  }
}
function upload(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  if (
    !file.size ||
    file.size > 4194304 ||
    !/\.(pptx|docx|pdf|txt|md)$/i.test(file.name)
  ) {
    ElMessage.warning(
      "请选择不超过 4 MB 的 PPTX、DOCX、PDF、TXT 或 Markdown 文件"
    );
    return;
  }
  run(async () => {
    const { data } = await archiveFile(file);
    tab.value = "files";
    selectedFile.value = undefined;
    ElMessage.info(
      (data.duplicate ? "已归档过，未重复添加" : "归档完成") +
        "，关联 " +
        data.count +
        " 条问答。" +
        data.note
    );
  });
}
const tab = ref("all");
const keyword = ref("");
const category = ref("");
const current = ref<Entry>();
const busy = ref(false);
const error = ref("");
const visible = ref(false);
const form = ref<Article>();
const aliases = ref("");
const reason = ref("");
const editing = ref(false);
const reviewer = computed(
  () =>
    center.value?.can_review &&
    current.value?.status === "pending" &&
    current.value?.author_id !== center.value?.user_id
);
const rows = computed(() =>
  (center.value?.items || [])
    .map(item => ({
      item,
      article: (item.draft || item.live)!
    }))
    .filter(
      ({ item, article }) =>
        (!selectedFile.value ||
          selectedFile.value.entry_ids.includes(item.id)) &&
        (tab.value === "all" || item.status === tab.value) &&
        (!category.value || category.value === article.category) &&
        [
          article.question,
          ...article.aliases,
          article.answer,
          article.source
        ].some(v => v.includes(keyword.value.trim()))
    )
    .sort((a, b) => b.item.updated_at.localeCompare(a.item.updated_at))
);

async function run(action?: () => Promise<unknown>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    if (action) {
      await action();
      dialog.value = false;
      visible.value = false;
      ElMessage.success("操作成功");
    }
    center.value = (await loadCenter()).data;
    files.value = (await listFiles()).data;
    classOptions.value = (await materialClasses()).data;
  } catch (e: any) {
    const detail = e?.response?.data?.detail;
    error.value =
      typeof detail === "string"
        ? detail
        : "操作未完成，请检查填写内容和网络后刷新核对。";
    if (
      (!visible.value && !dialog.value) ||
      [401, 403].includes(e?.response?.status)
    ) {
      center.value = undefined;
      dialog.value = false;
      visible.value = false;
    }
    ElMessage.error(error.value);
  } finally {
    busy.value = false;
  }
}
function open(row?: Entry, question = "") {
  current.value = row;
  const source = row?.draft || row?.live;
  form.value = source
    ? {
        question: source.question,
        category: source.category,
        answer: source.answer,
        source: source.source,
        aliases: source.aliases
      }
    : { question, category: "", answer: "", source: "", aliases: [] };
  aliases.value = form.value.aliases.join("；");
  reason.value = "";
  editing.value =
    !row ||
    row.status === "published" ||
    (row.status !== "pending" && row.author_id === center.value?.user_id);
  visible.value = true;
}
function save() {
  const article = form.value!;
  if (
    ![article.category, article.question, article.answer, article.source].every(
      v => v.trim()
    )
  ) {
    ElMessage.warning("请填写分类、问题、答复和依据");
    return;
  }
  const data = {
    ...article,
    aliases: aliases.value
      .split(/[；;\n]/)
      .map(v => v.trim())
      .filter(Boolean)
  };
  run(async () => {
    await saveDraft(
      current.value?.id || "new",
      current.value?.revision || 0,
      data
    );
    keyword.value = "";
    category.value = "";
    tab.value = "draft";
    selectedFile.value = undefined;
  });
}
async function confirmAction(title: string, action: () => Promise<unknown>) {
  try {
    await ElMessageBox.confirm(title, "确认操作", {
      confirmButtonText: "确定",
      cancelButtonText: "取消"
    });
  } catch {
    return;
  }
  await run(action);
}
onMounted(() => run());
</script>

<template>
  <main v-loading="busy" class="knowledge">
    <header>
      <div>
        <h2>知识库管理中心</h2>
        <p v-if="center?.admin_only">
          当前仅开放管理端。可整理、审核和发布内容，小程序和企微尚未接入此知识库。
        </p>
        <p v-else>已接入知识库的企微机器人和「问小塾」可在下次读取时获取已审核内容。</p>
      </div>
      <div>
        <input
          ref="fileInput"
          hidden
          type="file"
          accept=".pptx,.pdf,.docx,.txt,.md"
          @change="upload"
        />
        <el-button @click="run()">刷新</el-button>
        <el-button v-if="center" @click="fileInput?.click()">上传资料</el-button
        ><el-button v-if="center" type="primary" @click="open()"
          >新增问答</el-button
        >
      </div>
    </header>
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <template v-if="center">
      <el-tabs v-model="tab">
        <el-tab-pane name="all" :label="'全部问答 ' + center.items.length" />
        <el-tab-pane
          v-for="(name, key) in labels"
          :key="key"
          :name="key"
          :label="
            name + ' ' + center.items.filter(i => i.status === key).length
          "
        />
        <el-tab-pane
          name="feedback"
          :label="'待处理反馈 ' + center.feedback.length"
        />
        <el-tab-pane name="files" :label="'资料归档 ' + files.length" />
      </el-tabs>
      <template v-if="tab === 'files'">
        <el-dialog
          v-model="dialog"
          title="申请开放学长下载"
          width="min(480px,94vw)"
          destroy-on-close
        >
          <template v-if="listing && materialRow">
            <p>{{ materialRow.filename }}</p>
            <el-alert
              type="warning"
              :closable="false"
              title="班级只用于查找。文件审核通过且小程序接入后，所有已绑定的学长都可下载完整文件。"
            />
            <el-form label-position="top">
              <el-form-item label="适用班级">
                <el-select
                  v-model="listing.class_org_unit_id"
                  filterable
                  clearable
                  :value-on-clear="null"
                  placeholder="通用（不限班级）"
                >
                  <el-option
                    v-for="c in classOptions"
                    :key="c.id"
                    :label="c.name"
                    :value="c.id"
                  />
                </el-select>
              </el-form-item>
              <el-form-item label="学习进度（按学习顺序填写）">
                第
                <el-input-number
                  v-model="listing.study_year"
                  :min="1"
                  :max="3"
                  :precision="0"
                  size="small"
                />
                学年 第
                <el-input-number
                  v-model="listing.study_month"
                  :min="1"
                  :max="12"
                  :precision="0"
                  size="small"
                />
                个月
              </el-form-item>
              <el-form-item label="会议类型">
                <el-radio-group v-model="listing.meeting">
                  <el-radio value="班会">班会</el-radio
                  ><el-radio value="小组学习会">小组学习会</el-radio>
                </el-radio-group>
              </el-form-item>
              <el-form-item label="资料类型">
                <span v-if="listing.material === 'PPT'">PPT</span>
                <el-radio-group v-else v-model="listing.material">
                  <el-radio value="流程">流程</el-radio
                  ><el-radio value="讲义">讲义</el-radio>
                </el-radio-group>
              </el-form-item>
            </el-form>
          </template>
          <template #footer>
            <el-button @click="dialog = false">取消</el-button>
            <el-button
              :disabled="!listing?.study_month || !listing?.study_year"
              :loading="busy"
              type="primary"
              @click="run(() => shareFile(materialRow!, 'submit', listing))"
              >提交下载审核</el-button
            >
          </template>
        </el-dialog>
        <el-alert
          type="info"
          :closable="false"
          title="每份不超过 4 MB。PPTX、DOCX 和 PDF 可单独申请开放下载，TXT 和 Markdown 仅用于归档与提取问答。发布问答不会开放原件。"
        />
        <el-table :data="files" empty-text="暂无归档资料">
          <el-table-column label="归档原件" min-width="240"
            ><template #default="{ row }">
              <strong>{{ row.filename }}</strong>
              <p>
                {{ row.file_id.slice(0, 8) }} · {{ row.category }} ·
                {{ Math.ceil(row.byte_size / 1024) }} KB ·
                {{ row.created_at.slice(0, 10) }}
              </p>
            </template></el-table-column
          >
          <el-table-column label="提取结果" prop="note" min-width="205" />
          <el-table-column label="学长下载" min-width="225">
            <template #default="{ row }">
              <span v-if="row.share_status === 'blocked'">仅归档</span>
              <template v-else-if="row.share_status === 'private'">
                <el-button
                  v-if="row.author_id === center.user_id"
                  type="primary"
                  link
                  @click="prepare(row as Archive)"
                  >申请开放下载</el-button
                >
                <span v-else>未开放</span>
              </template>
              <template v-else>
                <el-tag
                  :type="
                    row.share_status === 'published' ? 'success' : 'warning'
                  "
                  >{{
                    row.share_status === "published"
                      ? center.admin_only
                        ? "审核通过，待小程序接入"
                        : "全体学长可下载"
                      : "下载待审核"
                  }}</el-tag
                >
                <p>
                  {{ row.class_name || "通用" }} · 第{{
                    row.study_year
                  }}学年第{{ row.study_month }}个月 · {{ row.meeting
                  }}{{ row.material }}
                </p>
                <template
                  v-if="
                    row.share_status === 'pending' &&
                    center.can_review &&
                    row.author_id !== center.user_id
                  "
                >
                  <el-button
                    type="primary"
                    link
                    @click="
                      confirmAction(
                        '请核对原件、隐藏页、批注、备注、链接和使用授权。确认允许所有已绑定的学长跨班下载这份完整文件？',
                        () => shareFile(row as Archive, 'approve')
                      )
                    "
                    >审核开放</el-button
                  >
                  <el-button
                    link
                    @click="
                      confirmAction('退回下载申请？', () =>
                        shareFile(row as Archive, 'reject')
                      )
                    "
                    >退回</el-button
                  >
                </template>
                <el-button
                  v-else
                  link
                  @click="
                    confirmAction('确认撤回？此前已下载的副本无法收回。', () =>
                      shareFile(row as Archive, 'withdraw')
                    )
                  "
                  >{{
                    row.share_status === "published" ? "下架" : "撤回申请"
                  }}</el-button
                >
              </template>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="225"
            ><template #default="{ row }">
              <el-button
                link
                type="primary"
                :disabled="!row.entry_ids.length"
                @click="showFile(row as Archive)"
                >关联问答 {{ row.entry_ids.length }}</el-button
              >
              <el-button link @click="download(row as Archive)"
                >下载原件</el-button
              >
            </template></el-table-column
          >
        </el-table>
      </template>
      <template v-else-if="tab !== 'feedback'">
        <div class="filters">
          <el-tag v-if="selectedFile" closable @close="showFile()"
            >资料 {{ selectedFile.file_id.slice(0, 8) }}</el-tag
          >
          <el-input
            v-model="keyword"
            clearable
            placeholder="搜索问题、其他问法、答复或来源"
          />
          <el-select v-model="category" clearable placeholder="所有分类"
            ><el-option v-for="c in center.categories" :key="c" :value="c"
          /></el-select>
        </div>
        <el-table
          :data="rows"
          empty-text="没有符合条件的问答"
          row-key="item.id"
        >
          <el-table-column label="问题和答复" min-width="270">
            <template #default="{ row }"
              ><strong>{{ row.article.question }}</strong>
              <p class="summary">{{ row.article.answer }}</p></template
            >
          </el-table-column>
          <el-table-column label="分类和范围" width="155">
            <template #default="{ row }"
              >{{ row.article.category }}
              <p>
                {{
                  row.article.category === "运营办理"
                    ? "仅授权企微人员"
                    : "小程序和企微"
                }}
              </p></template
            >
          </el-table-column>
          <el-table-column label="状态" width="145">
            <template #default="{ row }"
              ><el-tag
                :type="
                  row.item.status === 'published'
                    ? 'success'
                    : row.item.status === 'returned'
                      ? 'danger'
                      : 'warning'
                "
                >{{ labels[row.item.status] }}</el-tag
              >
              <p v-if="row.item.live && row.item.draft">
                原答复仍生效
              </p></template
            >
          </el-table-column>
          <el-table-column label="操作" width="110" fixed="right">
            <template #default="{ row }"
              ><el-button link type="primary" @click="open(row.item)">{{
                row.item.status === "pending" ? "查看审核" : "查看详情"
              }}</el-button></template
            >
          </el-table-column>
        </el-table>
      </template>
      <el-table v-else :data="center.feedback" empty-text="暂无待处理反馈">
        <el-table-column
          prop="question"
          label="用户主动反馈的问题"
          min-width="240"
        />
        <el-table-column prop="channel" label="来源" width="100" />
        <el-table-column label="操作" width="190">
          <template #default="{ row }">
            <el-button
              link
              type="primary"
              @click="open(undefined, row.question)"
              >转为问答</el-button
            >
            <el-button
              link
              @click="
                confirmAction('确认该问题已处理？', () =>
                  resolveFeedback(row.feedback_id)
                )
              "
              >标记已处理</el-button
            >
          </template>
        </el-table-column>
      </el-table>
    </template>
    <el-drawer
      v-model="visible"
      size="min(580px,100vw)"
      :title="current ? labels[current.status] + ' · 问答详情' : '新增问答'"
      destroy-on-close
    >
      <template v-if="form">
        <el-button
          v-if="original"
          type="primary"
          link
          @click="download(original)"
          >核对原件 · {{ original.filename }}</el-button
        >
        <el-alert
          v-if="current?.reason"
          :title="'退回原因 · ' + current.reason"
          type="warning"
          :closable="false"
        />
        <details v-if="current?.live && current?.draft" open>
          <summary>当前已发布版本</summary>
          <strong>{{ current.live.question }}</strong>
          <div>{{ current.live.answer }}</div>
          <p>
            {{ current.live.category }} · {{ current.live.source }} ·
            {{ current.live.aliases.join("、") }}
          </p>
        </details>
        <section v-if="!editing" class="preview">
          <h3>{{ current?.status === "pending" ? "待审答复" : "草稿内容" }}</h3>
          <p>
            {{ form.category }} ·
            {{
              form.category === "运营办理"
                ? "仅授权企微人员"
                : "公开至小程序和企微"
            }}
          </p>
          <strong>{{ form.question }}</strong>
          <div>{{ form.answer }}</div>
          <p>依据 · {{ form.source }}</p>
          <p v-if="aliases">其他问法 · {{ aliases }}</p>
        </section>
        <el-form v-else label-position="top" :disabled="busy">
          <el-form-item label="分类" required
            ><el-select v-model="form.category" placeholder="选择分类">
              <el-option
                v-for="c in center?.categories"
                :key="c"
                :value="c"
                :disabled="
                  !!current &&
                  (c === '运营办理') !==
                    ((current.live || current.draft)?.category === '运营办理')
                "
              /> </el-select
          ></el-form-item>
          <el-alert
            :type="form.category === '运营办理' ? 'warning' : 'info'"
            :closable="false"
            :title="
              form.category === '运营办理'
                ? '仅供有跟进权限的企微人员查看'
                : '公开答复，请勿填写个人信息、仅限本塾的政策或内部资料'
            "
          />
          <el-form-item label="问题" required
            ><el-input v-model="form.question" maxlength="54" show-word-limit
          /></el-form-item>
          <el-form-item label="其他问法"
            ><el-input
              type="textarea"
              autosize
              v-model="aliases"
              placeholder="用分号分隔，最多 16 条"
          /></el-form-item>
          <el-form-item label="答复" required
            ><el-input
              v-model="form.answer"
              type="textarea"
              :rows="5"
              maxlength="500"
              show-word-limit
          /></el-form-item>
          <el-form-item label="依据或来源" required
            ><el-input
              v-model="form.source"
              maxlength="50"
              placeholder="例如《加入守则》"
          /></el-form-item>
        </el-form>
        <el-input
          v-if="reviewer"
          v-model="reason"
          placeholder="退回时请说明原因"
          maxlength="180"
        />
        <p v-if="current?.status === 'pending' && !reviewer">
          等待另一位有全局审核权限的人员审核。
        </p>
      </template>
      <template #footer>
        <el-button @click="visible = false">关闭</el-button>
        <el-button v-if="editing" type="primary" :loading="busy" @click="save"
          >保存草稿</el-button
        >
        <el-button
          v-if="editing && current?.status === 'draft'"
          :disabled="busy"
          @click="
            confirmAction('将提交上次保存的草稿，未保存的改动不会提交。', () =>
              decide(current!, 'submit')
            )
          "
          >提交已存草稿</el-button
        >
        <template v-if="reviewer">
          <el-button
            :disabled="busy || !reason.trim()"
            @click="run(() => decide(current!, 'reject', reason))"
            >退回修改</el-button
          >
          <el-button
            type="primary"
            :disabled="busy"
            @click="
              confirmAction(
                '确认发布这份答复？小程序和企微接入后将按可见范围使用。',
                () => decide(current!, 'approve')
              )
            "
            >审核并发布</el-button
          >
        </template>
      </template>
    </el-drawer>
  </main>
</template>

<style scoped>
.knowledge {
  background: var(--el-bg-color);
  padding: 24px;
  border-radius: 12px;
  color: var(--el-text-color-primary);
}
header,
.filters {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
  margin-bottom: 20px;
}
header {
  justify-content: space-between;
}
h2 {
  font-size: 21px;
  font-weight: 600;
}
p {
  color: var(--el-text-color-secondary);
  font-size: 13px;
  line-height: 1.6;
  margin: 4px 0;
}
.filters .el-input {
  max-width: 360px;
}
.filters .el-select {
  width: 180px;
}
.summary {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.preview {
  margin-bottom: 20px;
  overflow-wrap: anywhere;
  line-height: 1.8;
}
.preview h3 {
  margin: 0;
}
.preview p {
  color: var(--el-text-color-regular);
  margin: 10px 0;
}
details,
.el-alert {
  margin-bottom: 18px;
}
details {
  background: var(--el-fill-color-light);
  border-radius: 8px;
  padding: 14px;
  overflow-wrap: anywhere;
}
summary {
  cursor: pointer;
  margin-bottom: 8px;
}
</style>
