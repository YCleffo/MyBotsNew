<script setup lang="ts">
import {onMounted,ref,watch} from 'vue'
import {Ban,Copy,Link2,LockKeyhole,Pencil} from '@lucide/vue'
import {api,read,date,copy,filesLabel,type Models} from './client'
import {go,notify,report,revision,run,sharedEdit,sheet} from './state'
import Modal from './Modal.vue'
const shares=ref<Models['Share'][]>([])
const selected=ref<Models['Share']>()
const loading=ref(true),error=ref('')
const expired=(s:Models['Share'])=>new Date(s.expires_at).getTime()<Date.now()||!!(s.max_views&&s.views>=s.max_views)
async function load(){
  loading.value=true;error.value=''
  try{shares.value=await read(api.GET('/api/shares'))}
  catch(e){error.value=e instanceof Error?e.message:'Ошибка загрузки';report(e)}
  finally{loading.value=false}
}
async function revoke(key:string){
  await read(api.DELETE('/api/shares/{key}',{params:{path:{key}}}))
  selected.value=undefined;notify('Доступ отозван');await load()
}
watch(revision,load)
onMounted(load)
</script>
<template>
  <div v-if="error" class="alert" role="alert">{{error}} <button class="text-link" @click="load">Повторить</button></div>
  <small v-else-if="loading" role="status">Загружаем ссылки…</small>
  <div v-else-if="!shares.length" class="empty"><Link2/><h2>Поделитесь файлами</h2><p>Выберите файлы в медиатеке и нажмите «Поделиться». Здесь можно ограничить срок и отозвать доступ.</p><button class="primary" @click="go('library')">В медиатеку</button></div>
  <div class="stack">
    <article class="panel share-line" v-for="s in shares" :key="s.id">
      <LockKeyhole v-if="s.protected"/><Link2 v-else/>
      <div><b>{{ s.name }}</b><small>{{filesLabel(s.count)}} · Просмотры {{s.views}}{{s.max_views?' / '+s.max_views:''}}</small>
        <small>{{s.disabled?'Отозвана':expired(s)?'Истекла':'До '+date(s.expires_at)}} · {{s.allow_download?'Со скачиванием':'Просмотр'}}</small></div>
      <div class="inline" v-if="!s.disabled">
        <button v-if="!expired(s)" aria-label="Копировать" class="icon" @click="run(async()=>{await copy(s.url);notify('Ссылка скопирована')})"><Copy/></button>
        <button aria-label="Изменить" class="icon" @click="sharedEdit=s;sheet='share'"><Pencil/></button>
        <button aria-label="Отозвать" class="icon danger" @click="selected=s"><Ban/></button>
      </div>
    </article>
  </div>
  <Modal v-if="selected" title="Отозвать ссылку?" @close="selected=undefined">
    <div class="stack"><p>Доступ к подборке «{{selected.name}}» закроется для всех получателей.</p>
    <button class="primary destructive" @click="run(()=>revoke(selected!.id))">Отозвать</button></div>
  </Modal>
</template>
