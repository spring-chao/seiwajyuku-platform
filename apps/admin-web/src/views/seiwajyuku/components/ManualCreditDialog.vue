<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import {
  createManualCreditProposal,
  searchManualCreditMembers,
  type CreditLedgerOrganizations,
  type ManualCreditMember
} from "@/api/learning-credits";
import { creditSettlementErrorMessage } from "@/utils/creditSettlementError";

const visible = defineModel<boolean>({ required: true });
const props = defineProps<{ organizations: CreditLedgerOrganizations; initialClassId: string }>();
const emit = defineEmits<{ created: [id: number] }>();
const classes = computed(() => props.organizations.classes.filter(row => row.can_add_manual));
const form = reactive({
  class_id: "", member_id: undefined as number | undefined,
  occurred_on: "", points: undefined as number | undefined, reason: ""
});
const options = ref<ManualCreditMember[]>([]);
const finding = ref(false);
const saving = ref(false);
const error = ref("");
let searchVersion = 0;
let retry: { signature: string; id: string } | undefined;

const optionLabel = (row: ManualCreditMember) =>
  [row.name, row.member_code, row.group_name].filter(Boolean).join(" · ");
const classLabel = (row: CreditLedgerOrganizations["classes"][number]) =>
  [props.organizations.centers.find(center => center.id === row.center_id)?.name, row.name].filter(Boolean).join(" / ");

function clearMembers() {
  ++searchVersion;
  form.member_id = undefined;
  options.value = [];
  finding.value = false;
  error.value = "";
}

watch(visible, open => {
  clearMembers();
  if (!open) return;
  Object.assign(form, {
    class_id: classes.value.some(row => row.id === props.initialClassId) ? props.initialClassId : "",
    occurred_on: "", points: undefined, reason: ""
  });
});

async function search(value: string) {
  const version = ++searchVersion;
  const name = value.trim();
  finding.value = false;
  error.value = "";
  if (!name || !form.class_id) return;
  finding.value = true;
  try {
    const { data } = await searchManualCreditMembers({ class_id: form.class_id, name });
    if (version === searchVersion) options.value = data;
  } catch (cause) {
    if (version === searchVersion) {
      options.value = [];
      error.value = creditSettlementErrorMessage(cause, "学员读取失败", "query");
    }
  } finally {
    if (version === searchVersion) finding.value = false;
  }
}

async function save() {
  if (saving.value) return;
  const { class_id, member_id, occurred_on, points } = form;
  const reason = form.reason.trim();
  if (!class_id || !member_id || !occurred_on || points === undefined || !Number.isFinite(points) || points <= 0 || !reason) {
    error.value = "请选择班级和学员，填写日期、正分值及加分原因";
    return;
  }
  const data = { class_id, member_id, occurred_on, points: points.toFixed(2), reason };
  const signature = JSON.stringify(data);
  saving.value = true;
  error.value = "";
  try {
    if (retry?.signature !== signature) retry = { signature, id: crypto.randomUUID() };
    const response = await createManualCreditProposal({ ...data, request_id: retry.id });
    retry = undefined;
    visible.value = false;
    ElMessage.success("手工学分提案已创建，请提交审批");
    emit("created", response.data.id);
  } catch (cause) {
    error.value = creditSettlementErrorMessage(cause, "手工学分提案创建失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <el-dialog v-model="visible" title="手工添加学分" width="min(540px, 94vw)"
    :close-on-click-modal="false" :close-on-press-escape="!saving" :show-close="!saving">
    <el-alert title="创建标准学习学分提案，经独立审批和正式入账后计入账本。" type="info" :closable="false" show-icon />
    <el-form class="manual-form" label-position="top" :disabled="saving" @submit.prevent="save">
      <el-form-item label="班级" required>
        <el-select v-model="form.class_id" filterable placeholder="选择学员所在班级" @change="clearMembers">
          <el-option v-for="row in classes" :key="row.id" :label="classLabel(row)" :value="row.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="学员姓名" required>
        <el-select v-model="form.member_id" clearable filterable remote reserve-keyword
          :disabled="!form.class_id" :remote-method="search" :loading="finding"
          placeholder="输入姓名，核对学员编号和小组">
          <el-option v-for="row in options" :key="row.id" :label="optionLabel(row)" :value="row.id" />
        </el-select>
      </el-form-item>
      <div class="manual-fields">
        <el-form-item label="学分日期" required>
          <el-date-picker v-model="form.occurred_on" type="date" value-format="YYYY-MM-DD" placeholder="选择日期" />
        </el-form-item>
        <el-form-item label="分值" required>
          <el-input-number v-model="form.points" :precision="2" :min="0.01" :max="99999999.99" :controls="false" placeholder="输入分值" />
        </el-form-item>
      </div>
      <el-form-item label="加分原因" required>
        <el-input v-model="form.reason" type="textarea" :rows="3" maxlength="500" show-word-limit placeholder="填写核对后的业务原因" />
      </el-form-item>
      <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    </el-form>
    <template #footer>
      <el-button :disabled="saving" @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="save">创建提案</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.manual-form { margin-top: 16px; }
.manual-fields { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.manual-form :is(.el-select, .el-date-editor, .el-input-number) { width: 100%; }
</style>
