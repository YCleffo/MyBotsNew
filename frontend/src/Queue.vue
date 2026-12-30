<script setup lang="ts">
import {computed,onBeforeUnmount,onMounted,ref} from 'vue'
import {Check,CircleAlert,Clock3,CloudDownload,LoaderCircle,RefreshCw,Scissors,X} from '@lucide/vue'
import {api,date,read,type Models,uuid} from './client'
import {busy,go,lightbox,notify,queueCount,report,run,visibleFiles} from './state'
import {cancel,retry,transfers} from './uploads'
const info=ref<Models['Queue']>()
const activeOnly=ref(false)
const loading=ref(false)
const offset=ref(0)
const label:Record<string,string>={received:'Принято',queued:'В очереди',running:'Обработка',completed:'Загружено',
  failed:'Ошибка',partially_completed:'Частично',cancelled:'Отменено',pending:'Ожидает',leased:'Запуск',
  retry_wait:'Повтор позже',succeeded:'Готово',sent:'Отправлено',sending:'Отправляется'}
const waiting=(status:string)=>['pending','leased','retry_wait','queued','running','received'].includes(status)
const action:Record<string,string>={auto:'Авто',all:'Всё',audio:'Аудио',video:'Видео',document:'Файл',image:'Фото',video_note:'Кружочек',metadata_only:'Описание'}
const delivering=(r:Models['QueueItem'])=>!!r.delivery&&['sending','queued','pending'].includes(r.delivery)
const rows=computed(()=>info.value?.items||[])
const edits=computed(()=>info.value?.edits.filter(r=>!activeOnly.value||waiting(r.status))||[])
const files=computed(()=>transfers.value.filter(r=>r.status!=='done'&&r.status!=='cancelled'))
function status(row:Models['QueueItem']){
  if(row.deferred)return 'На паузе'
  if(row.status==='completed'&&row.delivery)return row.delivery==='failed'?'Ошибка отправки':row.delivery==='queued'?'В очереди Telegram':label[row.delivery]||'Отправляется'
  return label[row.status]||row.status
}
const problem=ref('')
let timer=0,sequence=0
function switchMode(active:boolean){
  if(activeOnly.value===active)return
  activeOnly.value=active
  info.value=undefined
  void refresh(0)
}
async function refresh(next=offset.value){
  if(document.hidden)return
  const request=++sequence
  loading.value=true
  try{
    const data=await read(api.GET('/api/queue',{params:{query:{offset:next,active:activeOnly.value}}}))
    if(request!==sequence)return
    info.value=data
    problem.value=''
    offset.value=next
    if(!next)queueCount.value=data.items.filter(i=>waiting(i.status)||delivering(i)).length+data.edits.filter(i=>waiting(i.status)).length
  }catch(e){
    if(request===sequence){
      problem.value=e instanceof Error?e.message:'Не удалось загрузить очередь'
      report(e)
    }
  }finally{if(request===sequence)loading.value=false}
}
async function remove(key:string,edit=false){
  const r=edit?await read(api.DELETE('/api/edits/{key}',{params:{path:{key}}})):await read(api.DELETE('/api/queue/{key}',{params:{path:{key}}}))
  notify(r.message);await refresh()
}
async function again(key:string){
  await read(api.POST('/api/queue/{key}/retry',{params:{path:{key}},body:{key:uuid()}}))
  notify('Повторный запрос поставлен в очередь без публикации в канал')
  await refresh(0)
}
async function output(asset:string){
  const f=await read(api.GET('/api/library/{asset}',{params:{path:{asset}}}))
  visibleFiles.value=[f];lightbox.value=f
}
function resume(){
  if(!document.hidden&&!loading.value)void refresh()
}
onMounted(()=>{
  void refresh()
  document.addEventListener('visibilitychange',resume)
  let idle=0
  timer=window.setInterval(()=>{
    if(loading.value||offset.value||document.hidden)return
    if(queueCount.value||problem.value||++idle>=4){idle=0;void refresh()}
  },3500)
})
onBeforeUnmount(()=>{sequence++;clearInterval(timer);document.removeEventListener('visibilitychange',resume)})
</script>
<template>
  <div class="toolbar"><div class="chips"><button :class="{active:!activeOnly}" @click="switchMode(false)">История</button>
    <button :class="{active:activeOnly}" @click="switchMode(true)">Активные · {{queueCount+files.length}}</button></div>
    <button class="icon boxed" aria-label="Обновить" @click="refresh()"><RefreshCw :class="{spin:loading}"/></button>
  </div>
  <div class="stack tasks" :aria-busy="loading">
    <div v-if="problem" class="alert" role="alert">{{problem}} <button class="text-link" @click="refresh()">Повторить</button></div>
    <div v-else-if="loading&&!info" class="empty" role="status"><LoaderCircle class="spin"/>Загружаем очередь…</div>
    <div v-for="(f,i) in files" :key="i" class="panel task">
      <CloudDownload/><div><b>{{f.file.name}}</b><small>{{f.message||'Загрузка с устройства · '+f.progress+'%'}}</small></div>
      <button v-if="f.status==='failed'" class="icon" @click="retry(f)" aria-label="Повторить"><RefreshCw/></button><button aria-label="Отменить" class="icon" @click="cancel(f)"><X/></button>
    </div>
    <div v-for="item in edits" :key="item.id" class="panel task">
      <Scissors/><div><b>{{ item.title }}</b><small>{{ date(item.created_at) }} · {{label[item.status]||item.status}}</small></div>
      <button class="soft" v-if="item.output" @click="run(()=>output(item.output!))">Открыть</button>
      <button v-if="waiting(item.status)" aria-label="Отменить обработку" class="icon" @click="run(()=>remove(item.id,true))"><X/></button>
    </div>
    <div v-for="item in rows" :key="item.id" class="panel task">
      <LoaderCircle v-if="(waiting(item.status)||delivering(item))&&!item.deferred" class="spin"/>
      <CircleAlert v-else-if="item.error" class="error"/>
      <Check v-else-if="item.delivery==='sent'&&item.status==='completed'" class="success"/>
      <Clock3 v-else/>
      <div><b>{{ item.label||item.source }} · {{action[item.action]}}</b>
        <small>{{date(item.queued_at)}} · {{status(item)}}<template v-if="item.count>1"> · {{item.done}} из {{item.count}}</template></small>
        <small v-if="item.next_attempt">Следующая попытка {{date(item.next_attempt)}}</small>
        <p v-if="item.error" class="error">{{item.error}}</p>
        <progress v-if="waiting(item.status)&&item.count>1" :value="item.done+item.failed" :max="item.count"></progress>
      </div>
      <button class="icon" v-if="waiting(item.status)" :disabled="busy" aria-label="Отменить загрузку" @click="run(()=>remove(item.id))"><X/></button>
      <button class="icon" v-else-if="!delivering(item)" :disabled="busy" aria-label="Повторить загрузку" @click="run(()=>again(item.id))"><RefreshCw/></button>
    </div>
    <div v-if="info&&!edits.length&&!rows.length&&!files.length" class="empty"><CloudDownload/><h2>{{ activeOnly?'Нет активных загрузок':'Загрузок пока нет' }}</h2>
      <p>Здесь можно следить за обработкой, отменить запрос или повторить его.</p>
      <button class="primary" @click="go('add')">Добавить</button></div>
    <div class="between" v-if="info&&(offset||info.more)">
      <button class="soft" :disabled="!offset" @click="refresh(offset-30)">Новее</button>
      <button class="soft" :disabled="!info.more" @click="refresh(offset+30)">Раньше</button>
    </div>
  </div>
</template>
