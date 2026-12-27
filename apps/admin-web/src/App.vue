<template>
  <el-config-provider :locale="currentLocale">
    <router-view />
    <ReDialog />
    <Xiaoshu />
  </el-config-provider>
</template>

<script lang="ts">
import Xiaoshu from "@/components/Xiaoshu.vue";
import { defineComponent } from "vue";
import { ElConfigProvider } from "element-plus";
import { ReDialog } from "@/components/ReDialog";
import zhCn from "element-plus/es/locale/lang/zh-cn";

export default defineComponent({
  name: "app",
  components: {
    [ElConfigProvider.name]: ElConfigProvider,
    ReDialog,
    Xiaoshu
  },
  computed: {
    currentLocale() {
      return zhCn;
    }
  }
});
</script>
