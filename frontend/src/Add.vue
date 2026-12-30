<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {ArrowDown,ArrowUpRight,Check,ChevronRight,Clipboard,CloudUpload,File,Link2,LoaderCircle,RefreshCw,Search,Send,X} from '@lucide/vue'
import {api,bytes,read,type Models,uuid} from './client'
import {folders,go,lightbox,linkDraft,notify,page,pendingFiles,queueCount,report,sources,user,visibleFiles} from './state'
import {cancel,enqueue,retry,transfers} from './uploads'
const mode=ref<'link'|'search'|'device'>('link')
const search=ref(''), hits=ref<Models['SearchResult'][]>([]),searched=ref(false)
const action=ref<Models['DownloadAction']>(user.value?.preferences.as_file?'document':'auto')
const start=ref(0),length=ref(60)
const working=ref(false),folder=ref<string|null>(null),picker=ref<HTMLInputElement>()
const key=ref(uuid())
const options:{label:string,value:Models['DownloadAction']}[]=[
  {label:'Авто',value:'auto'},{label:'Видео',value:'video'},{label:'Кружочек',value:'video_note'},
  {label:'Аудио',value:'audio'},{label:'Обложка',value:'image'},{label:'Файл',value:'document'},{label:'Всё',value:'all'}]
const supported=computed(()=>sources.value.filter(s=>!s.links_only))
const bookmarks=computed(()=>sources.value.filter(s=>s.links_only).map(s=>s.name).join(', '))
const query=ref('')
const results=computed(()=>supported.value.filter(s=>s.name.toLowerCase().includes(query.value.toLowerCase())))
watch([linkDraft,action,start,length],()=>{key.value=uuid()})
watch(page,p=>{if(p==='add')action.value=user.value?.preferences.as_file?'document':'auto'})
watch(folders,items=>{if(folder.value&&!items.some(f=>f.id===folder.value))folder.value=null})
watch(pendingFiles,files=>{
  if(files.length){mode.value='device';enqueue(files,folder.value);pendingFiles.value=[]}
},{immediate:true})
function choose(e:Event){
  const input=e.target as HTMLInputElement
  if(input.files?.length)enqueue(Array.from(input.files),folder.value)
  input.value=''
}
async function paste(){
  try{linkDraft.value=await navigator.clipboard.readText()}
  catch{notify('Удерживайте поле ссылки и выберите «Вставить».','error')}
}
async function submit(){
  if(working.value||!linkDraft.value.trim())return
  working.value=true
  try{
    const result=await read(api.POST('/api/submit',{body:{text:linkDraft.value.trim(),key:key.value,
      action:action.value,...(action.value==='video_note'?{start:start.value,duration:length.value}:{start:0,duration:60})}}))
    linkDraft.value='';queueCount.value++
    notify(result.deferred?'Загрузка отложена до окончания обслуживания':'Принято. Результат придёт в Telegram')
    go('queue')
  }catch(e){report(e)}finally{working.value=false}
}
async function find(){
  if(working.value||!search.value.trim())return
  working.value=true;searched.value=false;hits.value=[]
  try{hits.value=await read(api.POST('/api/search',{body:{text:search.value}}));searched.value=true}
  catch(e){report(e)}finally{working.value=false}
}
async function openUpload(asset:string){
  try{
    const file=await read(api.GET('/api/library/{asset}',{params:{path:{asset}}}))
    visibleFiles.value=[file];lightbox.value=file
  }catch(e){report(e)}
}
</script>
<template>
  <div class="add-layout">
    <div class="panel add-panel stack">
      <div class="segmented">
        <button :class="{active:mode==='link'}" @click="mode='link'"><Link2/> Ссылка</button>
        <button :class="{active:mode==='search'}" @click="mode='search'"><Search/> Поиск</button>
        <button :class="{active:mode==='device'}" @click="mode='device'"><CloudUpload/> Файлы</button>
      </div>
      <form class="stack" v-if="mode==='link'" @submit.prevent="submit">
        <label>Ссылка на публикацию
          <textarea v-model="linkDraft" required maxlength="4096" inputmode="url" placeholder="Вставьте одну или несколько ссылок" rows="5" @keydown.ctrl.enter="submit"></textarea>
        </label>
        <div class="between"><small>До {{ user?.max_links }} ссылок за раз</small><button type="button" class="text-link" @click="paste"><Clipboard/> Вставить</button></div>
        <h3>Что отправить</h3>
        <div class="chips wrap"><button v-for="o in options" :key="o.value" type="button" :class="{active:action===o.value}" @click="action=o.value">{{o.label}}</button></div>
        <div class="two" v-if="action==='video_note'">
          <label>Начало, сек<input v-model.number="start" type="number" min="0" max="86400" required></label>
          <label>Длина, сек<input v-model.number="length" type="number" min="1" max="60" required></label>
        </div>
        <button class="primary large" :disabled="!linkDraft.trim()||working"><LoaderCircle class="spin" v-if="working"/><Send v-else/> Скачать в Telegram</button>
        <small>Бот пришлёт результат в личный чат. Для источников с включённой публикацией копия также уйдёт в канал.</small>
        <button class="text-link" type="button" @click="go('channels')">Управление каналами <ChevronRight/></button>
      </form>
      <template v-else-if="mode==='search'">
        <form @submit.prevent="find" class="stack">
          <label>Поиск видео на YouTube<input type="search" v-model.trim="search" maxlength="150" placeholder="Название, тема или автор" required></label>
          <button class="primary" :disabled="working||!search"><LoaderCircle class="spin" v-if="working"/><Search v-else/> Найти</button>
        </form>
        <p v-if="searched&&!hits.length">Нет подходящих видео. Попробуйте другой запрос.</p>
        <div v-for="(hit,i) in hits" :key="hit.url" class="result-row">
          <span>{{i+1}}</span><a :href="hit.url" target="_blank" rel="noreferrer">{{hit.title}} <ArrowUpRight :size="16"/></a>
          <button class="icon" @click="linkDraft=hit.url;mode='link'" aria-label="Выбрать видео"><ArrowDown/></button>
        </div>
      </template>
      <template v-else>
        <label>Куда сохранить<select v-model="folder"><option :value="null">Все файлы</option><option v-for="f in folders" :key="f.id" :value="f.id">{{f.title}}</option></select></label>
        <input type="file" ref="picker" multiple hidden @change="choose">
        <button class="uploader" @click="picker?.click()"><CloudUpload/><b>Выбрать файлы</b>
          <small>Или перетащите их сюда. До {{bytes(user?.upload_limit||0)}} на файл.</small>
        </button>
        <small>Если сеть пропадёт, выберите тот же файл ещё раз в течение суток. Загрузка продолжится с сохранённой позиции.</small>
      </template>
      <div v-for="(t,i) in transfers.filter(t=>t.status!=='cancelled')" :key="i" class="transfer">
        <File/><div class="grow"><b>{{t.file.name}}</b><small>{{t.message||({waiting:'В очереди',uploading:t.progress+'%',done:'Добавлено',failed:'Не загружено',cancelled:'Отменено'})[t.status]}}</small>
          <progress v-if="t.status==='uploading'" max="100" :value="t.progress"></progress></div>
        <button v-if="t.status==='done'&&t.asset" class="icon colored" @click="openUpload(t.asset)" aria-label="Открыть файл"><Check/></button>
        <template v-else><button class="icon" v-if="t.status==='failed'" aria-label="Повторить" @click="retry(t)"><RefreshCw/></button><button class="icon" aria-label="Отменить" @click="cancel(t)"><X/></button></template>
      </div>
    </div>
    <aside class="panel sources-box stack">
      <h2>Источники</h2>
      <div class="search"><Search/><input type="search" placeholder="Найти сайт" v-model.trim="query" aria-label="Сайт"></div>
      <div class="source-tags">
        <span v-for="s in results" :key="s.key" :class="{paused:s.paused_until}">{{s.name}}{{s.paused_until?' · пауза':''}}</span>
      </div>
      <small v-if="query&&!results.length" role="status">Совпадений нет. Попробуйте другое название.</small>
      <small>Для других сайтов можно использовать прямые ссылки на публичные файлы и страницы с открытыми медиа.</small>
      <small v-if="supported.some(s=>s.key==='yandex_music')">Яндекс Музыка — по ссылке на трек ищем полную запись с лицензией CC0 в Openverse и Internet Archive.</small>
      <small v-if="bookmarks">{{bookmarks}} — музыкальные закладки.</small>
    </aside>
  </div>
</template>
