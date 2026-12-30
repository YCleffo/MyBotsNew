<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {CircleAlert,ArrowDown, ArrowUp, Check, CheckCheck, ChevronRight, CircleCheck, Clock3,
  CloudUpload, Ellipsis, FileSearch, Folder, FolderPlus, HardDrive, Heart, Images, LayoutGrid,
  List, ListMusic, LoaderCircle, LockKeyhole, Music2, Pause, Play, Plus, Search,
  SlidersHorizontal, Sparkles, X} from '@lucide/vue'
import {api,ApiError, bytes, date, filesLabel, mediaURL, read, time, type Collection,type Filters,
  type Media,type Models,type Prefs} from './client'
import {activeList, back, busy, clearSelection, dismiss, filterView, folder, folderPath, folders,
  go, lightbox, loadLists, notify, page, playlist, playlists, query, report, restoredFilter, revision, run, savePrefs,
  select, selected, selecting, sheet, showActions, sources, user, visibleFiles} from './state'
import {listActions,modifyList,setFavorite} from './library'
import {play,playing,track} from './player'
import Modal from './Modal.vue'
import MediaArt from './MediaArt.vue'
import StudioArt from './StudioArt.vue'
import Usage from './Usage.vue'

const kind=ref<Filters['kind']>(null)
const source=ref('')
const onlyFavorites=ref(false)
const album=ref<string>()
const sort=ref<Filters['sort']>(user.value?.preferences.sort||'new')
const display=ref<Prefs['view']>(user.value?.preferences.view||'grid')
const music=computed(()=>page.value==='music')
const listMode=computed(()=>display.value==='rows'||music.value||!!playlist.value)
const foldersHere=computed(()=>page.value==='files'&&filterView.value==='all' ?
  folders.value.filter(f=>f.parent===folder.value&&f.title.toLowerCase().includes(query.value.toLowerCase())):[])
const playlistsHome=computed(()=>page.value==='playlists'&&!playlist.value)
const totals=ref({total:0,size:0,more:false})
const loading=ref(true)
const problem=ref('')
const recent=ref<Models['SavedQuery'][]>([])
const bookmarks=ref<Models['Bookmark'][]>([])
const linksMode=ref(false)
const focusing=ref(false)
const saving=ref('')
const safe=computed(()=>page.value==='safe')
const trash=computed(()=>page.value==='trash')
const chosen=computed(()=>new Set(selected.value.map(x=>x.id)))
const chips:{key:Filters['kind'],label:string}[]=[{key:null,label:'Все'},{key:'video',label:'Видео'},{key:'image',label:'Фото'},{key:'audio',label:'Аудио'},{key:'document',label:'Документы'},{key:'animation',label:'GIF'}]
const viewChoices:{key:Prefs['view'],label:string}[]=[{key:'grid',label:'Сетка'},{key:'masonry',label:'Мозаика'},{key:'rows',label:'Список'}]
const sortChoices:{key:Filters['sort'],label:string}[]=[{key:'new',label:'Сначала новые'},{key:'old',label:'Сначала старые'},{key:'size',label:'По размеру'},{key:'name',label:'По названию'},{key:'played',label:'По последнему запуску'}]
const usedFilter=computed(()=>!!(source.value||kind.value||query.value||onlyFavorites.value||album.value||filterView.value!=='all'))
const body=computed<Filters>(()=>({
  q:query.value.trim(),kind:music.value?'audio':kind.value,source:source.value,album:album.value,
  favorite:page.value==='favorites'||onlyFavorites.value,
  view:safe.value?'safe':trash.value?'trash':filterView.value!=='all'?filterView.value:page.value==='files'?'folder':'all',
  folder:filterView.value==='all'?folder.value:null,playlist:playlist.value,sort:sort.value,offset:0,limit:playlist.value?100:36,
}))
const canReorder=computed(()=>playlist.value&&!usedFilter.value&&!totals.value.more&&!selecting.value)
let seq=0, delay=0, blurDelay=0
let ctrl:AbortController|undefined
async function load(more=false){
  if(playlistsHome.value||linksMode.value){loading.value=false;return}
  const request=++seq
  ctrl?.abort()
  ctrl=new AbortController()
  loading.value=true;problem.value=''
  try{
    const response=await read(api.POST('/api/library',{body:{...body.value,offset:more?visibleFiles.value.length:0},signal:ctrl.signal}))
    if(request!==seq)return
    visibleFiles.value=more?[...visibleFiles.value,...response.items]:response.items
    totals.value={total:response.total,size:response.size,more:response.more}
  }catch(e){
    if(request!==seq)return
    if(e instanceof ApiError&&[401,403].includes(e.status))report(e)
    problem.value=e instanceof Error?e.message:'Ошибка загрузки'
  }
  finally{if(request===seq)loading.value=false}
}
async function saved(){
  if(!safe.value)recent.value=await read(api.GET('/api/queries'))
}
async function saveQuery(name:string,type:'filter'|'recent'){
  if(!name.trim()||safe.value)return
  await read(api.POST('/api/queries',{body:{filters:body.value,name:name.slice(0,150),kind:type}}))
  if(type==='filter'){notify('Фильтр сохранён');dismiss()}
  focusing.value=false;await saved()
}
async function forgetQuery(key:string){
  await read(api.DELETE('/api/queries/{key}',{params:{path:{key}}}));await saved()
}
async function dropBookmark(key:string){
  await read(api.DELETE('/api/bookmarks/{key}',{params:{path:{key}}}))
  bookmarks.value=bookmarks.value.filter(i=>i.id!==key)
}
function apply(item:Models['SavedQuery']){
  const f=item.filters
  const target=f.playlist?'playlists':f.view==='folder'?'files':f.view==='trash'?'trash':'library'
  const key=f.playlist||f.folder||null
  if(target!==page.value||key!==(playlist.value||folder.value)){
    go(target,key,f)
    return
  }
  restore(f)
  focusing.value=false;dismiss()
}
function restore(f:Models['SavedQuery']['filters']){
  query.value=f.q;kind.value=f.kind;source.value=f.source;sort.value=f.sort
  onlyFavorites.value=f.favorite;album.value=f.album||undefined
  filterView.value=['albums','played','duplicates'].includes(f.view)?f.view:'all'
}
// Apply after a navigation remount, before the first request.
if(restoredFilter.value){
  restore(restoredFilter.value)
  restoredFilter.value=undefined
}
function focusSearch(){window.clearTimeout(blurDelay);focusing.value=true}
function hideSearch(){blurDelay=window.setTimeout(()=>focusing.value=false,200)}
function reset(){
  kind.value=null;source.value='';query.value='';album.value=undefined
  onlyFavorites.value=false;filterView.value='all';focusing.value=false
}
function open(file:Media){
  if(selecting.value){select(file);return}
  if((music.value||playlist.value||file.kind==='audio')&&!safe.value&&!trash.value){
    void play(file,visibleFiles.value)
  }else lightbox.value=file
}
function toggleSelect(){
  if(selecting.value)clearSelection()
  else selecting.value=true
}
function chooseAll(){
  if(selected.value.length)selected.value=[]
  else selected.value=visibleFiles.value.slice(0,100)
}
async function reorder(index:number,direction:number){
  if(!playlist.value)return
  const next=[...visibleFiles.value]
  const [file]=next.splice(index,1)
  next.splice(index+direction,0,file)
  await modifyList(playlist.value,'reorder',{ids:next.map(f=>f.id)})
  visibleFiles.value=next
}
function newList(type:Collection['kind']){
  clearSelection();sheet.value=type==='folder'?'newFolder':'newPlaylist'
}
function cycleView(){
  const modes= viewChoices.map(v=>v.key)
  display.value=modes[(modes.indexOf(display.value)+1)%modes.length]
  void savePrefs({view:display.value}).catch(report)
}
async function saveOrder(){
  await savePrefs({view:display.value,sort:sort.value})
  dismiss()
}
watch([body,revision,linksMode],()=>{
  clearTimeout(delay)
  seq++;ctrl?.abort()
  if(!selecting.value&&!sheet.value)selected.value=[]
  delay=window.setTimeout(()=>load(),query.value?280:0)
})
onMounted(()=>{
  void load()
  void saved().catch(report)
  if(music.value)void read(api.GET('/api/bookmarks')).then(rows=>bookmarks.value=rows).catch(report)
  if(page.value==='files'||page.value==='playlists')void loadLists().catch(report)
})
onBeforeUnmount(()=>{seq++;ctrl?.abort();clearTimeout(delay);clearTimeout(blurDelay)})
</script>
<template>
  <div v-if="playlistsHome" class="stack">
    <div class="toolbar">
      <button class="soft" @click="newList('playlist')"><Plus/> Новый плейлист</button>
      <button class="ghost" @click="go('music')"><Music2/> Аудио</button>
    </div>
    <div v-if="playlists.length" class="playlists">
      <article v-for="list in playlists" :key="list.id" class="playlist-card">
        <button class="playlist-picture" @click="go('playlists',list.id)" :aria-label="list.title">
          <img v-if="list.cover" :src="mediaURL(list.cover,'thumb')" alt=""><ListMusic v-else/>
          <span class="round-play"><ChevronRight/></span>
        </button>
        <div class="inline"><button class="ellipsis" @click="go('playlists',list.id)"><b>{{ list.title }}</b></button>
          <button aria-label="Параметры плейлиста" class="icon" @click="listActions(list)"><Ellipsis/></button></div>
        <small>{{ filesLabel(list.count) }} · {{ bytes(list.size) }}</small>
      </article>
    </div>
    <div v-else class="empty"><ListMusic/><h2>Первый плейлист</h2><p>Соберите видео и аудио в один список. Его можно слушать, пока вы листаете медиатеку.</p>
      <button class="primary" @click="newList('playlist')">Создать плейлист</button></div>
  </div>
  <template v-else>
    <div v-if="page==='files'" class="toolbar file-tools">
      <button class="soft" @click="newList('folder')"><FolderPlus/> Новая папка</button>
      <button class="ghost" @click="sheet='storage'"><HardDrive/> Обзор памяти</button>
      <button v-if="activeList" aria-label="Действия с папкой" class="icon" @click="listActions(activeList)"><Ellipsis/></button>
    </div>
    <div v-if="folder" class="breadcrumbs scroll-x"><button @click="go('files')">Файлы</button>
      <template v-for="f in folderPath" :key="f.id"><ChevronRight/><button @click="go('files',f.id)">{{ f.title }}</button></template>
    </div>
    <div v-if="music" class="chips">
      <button :class="{active:!linksMode}" @click="linksMode=false">Аудио</button><button @click="go('playlists')">Плейлисты</button>
      <button :class="{active:linksMode}" @click="linksMode=true">Закладки</button>
    </div>
    <div v-if="linksMode" class="stack">
      <div v-if="!bookmarks.length" class="empty"><Music2/><h2>Ссылки на музыку</h2><p>Ссылки Spotify и SoundCloud хранятся здесь. Найденные записи CC0 появятся в разделе «Аудио».</p>
        <button class="primary" @click="go('add')">Добавить ссылку</button></div>
      <div v-for="link in bookmarks" :key="link.id" class="row panel">
        <Music2/><a :href="link.url" target="_blank" rel="noreferrer"><b>{{ link.title }}</b><small>{{ link.source }} · {{ date(link.created_at,true) }}</small></a>
        <button class="icon" aria-label="Удалить закладку" @click="run(()=>dropBookmark(link.id))"><X/></button>
      </div>
    </div>
    <template v-else>
      <div v-if="playlist && activeList" class="playlist-head panel">
        <img v-if="activeList.cover" :src="mediaURL(activeList.cover,'thumb')" alt=""><ListMusic v-else/>
        <div><b>{{ filesLabel(activeList.count) }}</b><p v-if="activeList.description">{{ activeList.description }}</p>
          <button v-if="visibleFiles.length" class="primary" @click="open(visibleFiles[0])"><Play fill="currentColor"/> Слушать</button></div>
        <button class="icon" aria-label="Изменить" @click="listActions(activeList)"><Ellipsis/></button>
      </div>
      <div class="toolbar searchbar">
        <div class="search">
          <Search/><input type="search" v-model="query" maxlength="150" placeholder="Поиск" aria-label="Поиск в медиатеке"
            @focus="focusSearch" @blur="hideSearch" @keydown.enter="run(()=>saveQuery(query,'recent'))">
          <kbd v-if="!query">Ctrl K</kbd>
          <div v-if="focusing && !query && recent.length" class="suggest panel" @mousedown.prevent>
            <div v-for="item in recent.slice(0,6)" :key="item.id" class="inline">
              <button @click="apply(item)"><Clock3 v-if="item.kind==='recent'"/><SlidersHorizontal v-else/> {{ item.name }}</button>
              <button class="icon" aria-label="Забыть" @click="run(()=>forgetQuery(item.id))"><X/></button>
            </div>
          </div>
        </div>
        <button class="soft filter-button" :class="{colored:usedFilter}" @click="sheet='filters'" aria-label="Фильтры"><SlidersHorizontal/><span>Фильтры</span></button>
        <button v-if="!music&&!playlist" class="icon boxed" aria-label="Сменить вид" @click="cycleView"><LayoutGrid v-if="listMode"/><List v-else/></button>
        <button class="icon boxed" :class="{colored:selecting}" aria-label="Выбрать файлы" @click="toggleSelect"><X v-if="selecting"/><CircleCheck v-else/></button>
      </div>
      <div class="kind-line">
        <div class="chips scroll-x" v-if="!music&&!playlist">
          <button v-for="chip in chips" :key="String(chip.key)" :class="{active:kind===chip.key}" @click="kind=chip.key">{{ chip.label }}</button>
        </div>
        <div v-if="music" class="chips scroll-x"><button :class="{active:onlyFavorites}" @click="onlyFavorites=!onlyFavorites"><Heart/> Избранное</button>
          <button :class="{active:filterView==='played'}" @click="filterView=filterView==='played'?'all':'played'"><Clock3/> Недавние</button></div>
        <small v-if="totals.total">{{ filesLabel(totals.total) }} · {{ bytes(totals.size) }}</small>
      </div>
      <div v-if="source||album||onlyFavorites&&!music||filterView!=='all'" class="active-filters">
        <span v-if="source">{{ sources.find(s=>s.key===source)?.name||'Мои файлы' }}</span>
        <span v-if="album">Альбом</span><span v-if="onlyFavorites">Избранное</span>
        <button class="text-link" @click="reset"><X/> Сбросить</button>
      </div>
      <div v-if="foldersHere.length" class="folders">
        <article class="panel" v-for="f in foldersHere" :key="f.id">
          <button @click="go('files',f.id)"><Folder fill="currentColor"/><span><b>{{ f.title }}</b><small>{{ filesLabel(f.count) }} · {{ bytes(f.size) }}</small></span></button>
          <button aria-label="Действия с папкой" class="icon" @click="listActions(f)"><Ellipsis/></button>
        </article>
      </div>
      <div v-if="problem" class="empty" role="alert"><CircleAlert/><p>{{ problem }}</p><button class="soft" @click="load()">Повторить</button></div>
      <div v-else-if="loading&&!visibleFiles.length" class="skeleton-grid" role="status" aria-label="Загружаем медиатеку"><div v-for="n in 6" :key="n"/></div>
      <div v-else-if="!visibleFiles.length&&!foldersHere.length" class="empty">
        <FileSearch v-if="usedFilter"/><LockKeyhole v-else-if="safe"/><Heart v-else-if="page==='favorites'"/>
        <Music2 v-else-if="music||playlist"/><Images v-else-if="trash"/><StudioArt v-else/>
        <h2>{{ usedFilter?'Ничего не найдено':safe?'Сейф пуст':trash?'Корзина пуста':page==='favorites'?'Сохраните любимое':music||playlist?'Добавьте первый трек':'Добавьте первый файл' }}</h2>
        <p v-if="usedFilter">Попробуйте другой запрос или сбросьте фильтры.</p>
        <p v-else-if="safe">В медиатеке выберите файл и нажмите «В сейф».</p>
        <p v-else-if="trash">Удалённые файлы можно восстановить, пока вы не убрали их из корзины.</p>
        <p v-else-if="page==='favorites'">Нажмите сердечко на любом файле в медиатеке.</p>
        <p v-else-if="playlist">В медиатеке выберите аудио или видео и нажмите «В плейлист».</p>
        <p v-else>Пришлите ссылку боту или загрузите {{ music?'аудиофайл':'фото, музыку или видео' }} с устройства.</p>
        <button v-if="usedFilter" class="soft" @click="reset">Сбросить фильтры</button>
        <button v-else-if="safe || trash || page==='favorites'||playlist" class="soft" @click="go('library')">В медиатеку</button>
        <button v-else class="primary" @click="go('add')"><CloudUpload/> Добавить файл или ссылку</button>
      </div>
      <div v-else :class="['media-list',listMode?'rows':display]">
        <article v-for="(file,i) in visibleFiles" :key="file.id" :class="['file-card',{chosen:chosen.has(file.id),nowplaying:track?.id===file.id}]">
          <button class="visual" :aria-label="file.title" @click="open(file)">
            <MediaArt :file="file" :style="display==='masonry'&&!listMode&&file.width&&file.height?{aspectRatio:String(Math.min(2,Math.max(.55,file.width/file.height)))}:{}"/>
            <span v-if="selecting" class="check-select"><Check v-if="chosen.has(file.id)"/></span>
            <span v-else-if="(file.kind==='video'||file.kind==='audio')&&!listMode" class="duration"><Play :size="11" fill="currentColor"/> {{ time((file.duration||0)/1000) }}</span>
            <span v-if="listMode&&track?.id===file.id" class="list-play"><Pause v-if="playing" fill="currentColor"/><Play v-else fill="currentColor"/></span>
            <span v-if="file.resume&&file.duration" class="resume" :style="{width:Math.min(100,file.resume/file.duration*100)+'%'}"></span>
          </button>
          <div class="file-meta">
            <button class="file-name" @click="open(file)"><b :title="file.title">{{ file.title }}</b>
              <small>{{ file.author||file.source_title }} · {{ listMode&&file.duration?time(file.duration/1000):bytes(file.size) }}</small></button>
            <small v-if="listMode" class="file-time">{{ date(file.created_at,true) }}</small>
            <div v-if="canReorder" class="reorder">
              <button class="icon" aria-label="Поднять" :disabled="!i || busy" @click="run(()=>reorder(i,-1))"><ArrowUp/></button>
              <button class="icon" aria-label="Опустить" :disabled="i===visibleFiles.length-1||busy" @click="run(()=>reorder(i,1))"><ArrowDown/></button>
            </div>
            <button v-if="!trash&&!safe&&!selecting" class="heart icon" :class="{liked:file.favorite}" :aria-label="file.favorite?'Убрать из избранного':'В избранное'" @click="setFavorite(file)"><Heart :fill="file.favorite?'currentColor':'none'"/></button>
            <button class="icon more" :aria-label="'Действия с '+file.title" @click="selecting?select(file):showActions(file)"><Ellipsis/></button>
          </div>
        </article>
      </div>
      <button v-if="!problem&&totals.more" class="soft center" @click="load(true)" :disabled="loading"><LoaderCircle v-if="loading" class="spin"/> Показать ещё</button>
      <div v-if="selecting" class="selection">
        <button class="icon" aria-label="Выбрать видимые" @click="chooseAll"><CheckCheck/></button>
        <b>Выбрано {{ selected.length }}</b>
        <button class="primary" :disabled="!selected.length" @click="sheet='actions'">Действия</button>
        <button class="icon" aria-label="Отменить" @click="clearSelection"><X/></button>
      </div>
    </template>
  </template>
  <Modal v-if="sheet==='filters'" title="Фильтры" @close="dismiss">
    <div class="stack">
      <label>Источник<select v-model="source"><option value="">Все источники</option><option value="upload">Мои файлы</option><option v-for="s in sources.filter(s=>!s.links_only)" :key="s.key" :value="s.key">{{ s.name }}</option></select></label>
      <label v-if="!playlist">Сортировка<select v-model="sort"><option v-for="s in sortChoices" :value="s.key" :key="s.key">{{ s.label }}</option></select></label>
      <div v-if="!music&&!playlist" class="segmented"><button v-for="mode in viewChoices" :key="mode.key" :class="{active:display===mode.key}" @click="display=mode.key">{{ mode.label }}</button></div>
      <label v-if="!trash&&!safe&&page!=='favorites'" class="switch">Только избранное<input type="checkbox" v-model="onlyFavorites"></label>
      <label v-if="page==='library'">Подборка<select v-model="filterView"><option value="all">Все файлы</option><option value="albums">Альбомы</option><option value="played">Недавно открытые</option><option value="duplicates">Дубликаты</option></select></label>
      <button v-if="!safe&&!playlist" class="text-link" @click="saving=query;sheet='savedSearch'"><Sparkles/> Запомнить фильтр</button>
      <div class="toolbar"><button class="soft" @click="reset();dismiss()">Сбросить</button><button class="primary grow" @click="run(saveOrder)">Готово</button></div>
    </div>
  </Modal>
  <Modal v-if="sheet==='savedSearch'" title="Сохранить фильтр" @close="back">
    <form class="stack" @submit.prevent="run(()=>saveQuery(saving,'filter'))"><input v-model.trim="saving" required maxlength="100" placeholder="Название"><button class="primary">Сохранить</button></form>
  </Modal>
  <Usage v-if="sheet==='storage'"/>
</template>
