<script setup lang="ts">
import {ref,watch} from 'vue'
import {FileText,Image,Music2,Video} from '@lucide/vue'
import {mediaURL,type Models} from './client'
const props=defineProps<{file:Pick<Models['File'],'id'|'kind'|'title'>,share?:string}>()
const failed=ref(false)
watch(()=>props.file.id,()=>{failed.value=false})
</script>
<template>
  <div :class="['media-art',file.kind]">
    <img v-if="!failed && file.kind!=='document' && file.kind!=='unknown'" loading="lazy" decoding="async" alt="" :src="mediaURL(file.id,'thumb',share)" @error="failed=true">
    <template v-else>
      <div v-if="file.kind==='audio'" class="vinyl"><Music2/></div>
      <component v-else :is="file.kind==='image'?Image:file.kind==='video'?Video:FileText"/>
    </template>
  </div>
</template>
