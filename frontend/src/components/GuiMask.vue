<script setup lang="ts">
/** 全局 GUI 占用遮罩：客户端自动化执行期间锁定用户输入（替代旧 guiMask()）。 */
import { useClientStore } from "@/stores/client";
const client = useClientStore();
</script>

<template>
  <div v-if="client.status?.busy" class="gui-mask">
    <div>
      ⚠ 客户端自动化执行中<span v-if="client.status?.owner">：{{ client.status.owner }}</span><br>
      <b>请勿移动鼠标、勿按键盘</b>，执行完成后自动恢复
    </div>
  </div>
</template>

<style scoped>
.gui-mask { position: fixed; inset: 0; z-index: 9999;
  background: rgba(20, 26, 34, 0.72); color: #fff;
  display: flex; align-items: center; justify-content: center;
  text-align: center; font-size: 17px; line-height: 2; cursor: not-allowed; }
</style>
