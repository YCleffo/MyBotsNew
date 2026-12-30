<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {ChevronRight,Copy,LoaderCircle,Trash2} from '@lucide/vue'
import {api,bytes,filesLabel,read,type Models} from './client'
import {dismiss,filterView,go,report,user} from './state'
import Modal from './Modal.vue'
const emit=defineEmits<{close:[]}>()
function close(){dismiss();emit('close')}
const info=ref<Models['Usage']>()
const names:Record<string,string>={video:'Видео',audio:'Аудио',image:'Фото',document:'Документы',animation:'GIF',unknown:'Прочее'}
onMounted(async()=>{try{info.value=await read(api.GET('/api/usage'))}catch(e){report(e);close()}})
function duplicates(){go('library');filterView.value='duplicates'}
</script>
<template>
  <Modal title="Обзор памяти" @close="close">
    <div class="stack" v-if="info">
      <div class="metric"><strong>{{ bytes(info.bytes) }}</strong><small>{{ filesLabel(info.count) }} в медиатеке · без корзины и сейфа</small></div>
      <div class="bar-split"><i v-for="(size,kind) in info.sizes" :key="kind" :style="{width:(size/Math.max(info.bytes,1)*100)+'%'}"/></div>
      <div v-for="(size,kind) in info.sizes" :key="kind" class="between"><span>{{ names[kind] }} · {{ info.kinds[kind] }}</span><b>{{ bytes(size) }}</b></div>
      <small>Лимит собственных загрузок и копий — {{ bytes(user?.quota||0) }}.</small>
      <div class="panel menu-block">
        <button class="row" @click="duplicates"><Copy/><span>Повторяющиеся файлы · {{ info.duplicates }}</span><ChevronRight/></button>
        <button class="row" @click="go('trash')"><Trash2/><span>Корзина · {{ info.trash }}</span><ChevronRight/></button>
      </div>
      <template v-if="Object.keys(info.sources).length">
        <h3>По источникам</h3><div v-for="(n,name) in info.sources" :key="name" class="between"><span>{{ name }}</span><small>{{ filesLabel(n) }}</small></div>
      </template>
    </div>
    <LoaderCircle v-else class="spin"/>
  </Modal>
</template>
