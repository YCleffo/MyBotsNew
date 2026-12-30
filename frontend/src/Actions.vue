<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {ArrowUpFromLine, AudioLines, CirclePlay, Download, FileDown, FolderInput, Heart,
  Info, Link2, ListMusic, LockKeyhole, Pencil, Plus, RotateCcw, Scissors, Send, Tag, Trash2,
  Image, Folder, Unlock, Check, Ellipsis} from '@lucide/vue'
import {api,bytes,date,filesLabel,mediaURL,read,saveBlob,time} from './client'
import {activeList,busy,changed,dismiss,editingList,filterView,folder,folders,go,loadLists,notify,
  page,playlist,playlists,run,selected,sharedEdit,sheet,visibleFiles, type Sheet} from './state'
import {bulk,modifyList,sendFiles} from './library'
import Modal from './Modal.vue'
import ShareEditor from './ShareEditor.vue'
import Safe from './Safe.vue'
import MediaArt from './MediaArt.vue'
const first=computed(()=>selected.value[0])
const single=computed(()=>selected.value.length===1)
const ids=computed(()=>selected.value.map(f=>f.id))
const favorite=computed(()=>selected.value.every(file=>file.favorite))
const editing=ref(false)
const text=ref('')
const details=ref('')
const start=ref(0),duration=ref(60)
const total=computed(()=>Math.max(1,Math.ceil((first.value?.duration||86400000)/1000)))
const title=computed(()=>{
  const labels:Partial<Record<Sheet,string>>={
    actions:single.value?'Действия':filesLabel(selected.value.length),
    rename:'Переименовать',tags:'Теги',trash:page.value==='trash'?'Удалить из медиатеки?':'В корзину?',
    addToPlaylist:'В плейлист',newFolder:'Новая папка',newPlaylist:'Новый плейлист',
    share:sharedEdit.value?'Изменить ссылку':'Поделиться',circle:'Видеокружок',viewInfo:'О файле',
    move:'Переместить',moveList:'Куда переместить',hide:'Сейф',listCover:'Обложка плейлиста',
    collection:editingList.value?.title||'Подборка',description:'Описание',
    confirmDeleteList:editingList.value?.kind==='folder'?'Удалить папку?':'Удалить плейлист?',
  }
  return sheet.value?labels[sheet.value]||'MyBots':'MyBots'
})
watch(sheet,value=>{
  if(value==='rename')text.value=(editing.value?editingList.value?.title:first.value?.title)||''
  else if(value==='description')details.value=editingList.value?.description||''
  else if(value==='tags')text.value=single.value?first.value.tags.join(', '):''
  else text.value=''
  if(value==='circle'){start.value=0;duration.value=Math.min(60,total.value)}
},{immediate:true})
async function createList(){
  const kind=sheet.value==='newFolder'?'folder':'playlist'
  const list=await read(api.POST('/api/collections',{body:{kind,title:text.value,description:details.value,
    ids:ids.value,parent:kind==='folder'?folder.value:null}}))
  await loadLists()
  const n=ids.value.length
  changed(n?'Файлы добавлены':kind==='folder'?'Папка создана':'Плейлист создан')
  if(kind==='playlist'&&!n)go('playlists',list.id)
}
async function saveText(){
  if(sheet.value==='tags'){
    await bulk('tags',{tags:text.value.split(',').map(t=>t.trim()).filter(Boolean)})
  }else if(sheet.value==='description'&&editingList.value){
    await modifyList(editingList.value.id,'describe',{description:details.value});changed('Описание сохранено')
  }else if(sheet.value==='rename'){
    if(editing.value&&editingList.value){await modifyList(editingList.value.id,'rename',{title:text.value});changed('Название обновлено')}
    else await bulk('rename',{title:text.value})
  }else await createList()
}
async function move(target:string|null){
  if(sheet.value==='moveList'&&editingList.value){
    await modifyList(editingList.value.id,'move',{parent:target});changed('Папка перемещена')
  }else await bulk('move',{folder:target})
}
async function add(key:string){
  if(sheet.value==='listCover')await modifyList(key,'cover',{cover:first.value.id})
  else await modifyList(key,'add',{ids:ids.value})
  changed('Плейлист обновлён')
}
async function deleteList(){
  if(!editingList.value)return
  const item=editingList.value
  await read(api.DELETE('/api/collections/{key}',{params:{path:{key:item.id}}}))
  if(item.id===activeList.value?.id)go(item.kind==='folder'?'files':'playlists',item.parent)
  await loadLists();changed('Файлы сохранены')
}
async function removeFromPlaylist(){
  if(!playlist.value)return
  await modifyList(playlist.value,'remove',{ids:ids.value})
  changed('Убрано из плейлиста')
}
async function archive(){
  const blob=await read(api.POST('/api/archive',{body:{ids:ids.value},parseAs:'blob'}))
  saveBlob(blob,'MyBots.zip');dismiss()
}
function share(){sharedEdit.value=undefined;sheet.value='share'}
function renameList(){editing.value=true;sheet.value='rename'}
async function openAlbum(){
  const id=first.value?.album
  if(!id)return
  const album=await read(api.POST('/api/library',{body:{album:id,limit:100,view:'all',sort:'new',offset:0,q:'',source:'',favorite:false}}))
  if(album.more){notify('В альбоме больше 100 файлов. Выберите часть вручную.','error');return}
  if(!album.items.length)return
  selected.value=album.items
  sheet.value='actions'
}
function showDuplicates(){
  dismiss();go('library');filterView.value='duplicates'
}
</script>
<template>
  <Modal :title="title" @close="dismiss">
    <div v-if="sheet==='actions' && first" class="action-sheet">
      <div v-if="single" class="summary"><MediaArt :file="first"/><span><b>{{first.title}}</b><small>{{first.source_title}} · {{bytes(first.size)}}</small></span>
        <button class="icon" aria-label="Сведения" @click="sheet='viewInfo'"><Info/></button>
      </div>
      <div v-if="page==='trash'" class="action-grid">
        <button @click="run(()=>bulk('restore'))"><RotateCcw/> Восстановить</button>
        <button class="danger" @click="sheet='trash'"><Trash2/> Удалить</button>
      </div>
      <div v-else-if="first.private" class="action-grid">
        <button @click="run(()=>bulk('reveal'))"><Unlock/> Из сейфа</button>
        <button v-if="single" @click="sheet='rename'"><Pencil/> Название</button>
        <a v-if="single" :href="mediaURL(first.id,'download')" download><Download/> Скачать</a>
      </div>
      <template v-else>
        <div class="action-grid">
          <button @click="run(()=>sendFiles('original'))"><Send/> В Telegram</button>
          <button v-if="single&&first.kind==='video'" @click="sheet='circle'"><CirclePlay/> Кружочек</button>
          <button v-if="single&&['video','audio','image','animation'].includes(first.kind)" @click="sheet='edit'"><Scissors/> Изменить</button>
          <a v-if="single" :href="mediaURL(first.id,'download')" download><Download/> Скачать</a>
          <button v-else @click="run(archive)" :disabled="busy"><Download/> {{busy?'Подготовка…':'Скачать ZIP'}}</button>
          <button @click="share"><Link2/> Поделиться</button>
          <button @click="run(()=>bulk(favorite?'unfavorite':'favorite'))"><Heart :fill="favorite?'currentColor':'none'"/> {{favorite?'Из избранного':'В избранное'}}</button>
        </div>
        <div class="menu-block">
          <button class="row" @click="run(()=>sendFiles('document'))"><FileDown/> Отправить как файл</button>
          <button v-if="single&&first.kind==='video'&&first.audio" class="row" @click="run(()=>sendFiles('audio'))"><AudioLines/> Аудиодорожка в чат</button>
          <button v-if="selected.every(f=>['video','audio'].includes(f.kind))" class="row" @click="sheet='addToPlaylist'"><ListMusic/> Добавить в плейлист</button>
          <button v-if="playlist" class="row" @click="run(removeFromPlaylist)"><ArrowUpFromLine/> Убрать из плейлиста</button>
          <button v-if="single&&['image','video'].includes(first.kind)&&playlists.length" class="row" @click="sheet='listCover'"><Image/> Обложка плейлиста</button>
          <button class="row" @click="sheet='move'"><FolderInput/> Переместить в папку</button>
          <button v-if="single" class="row" @click="sheet='rename'"><Pencil/> Переименовать</button>
          <button class="row" @click="sheet='tags'"><Tag/> Изменить теги</button>
          <button v-if="single&&first.album&&visibleFiles.filter(f=>f.album===first.album).length>1" class="row" @click="run(openAlbum)"><Check/> Выбрать альбом</button>
          <button class="row" @click="sheet='hide'"><LockKeyhole/> В сейф</button>
          <button class="row danger" @click="sheet='trash'"><Trash2/> В корзину</button>
        </div>
      </template>
    </div>
    <div v-else-if="sheet==='viewInfo'&&first" class="stack info">
      <b>{{first.title}}</b><small>{{first.filename}}</small>
      <p v-if="first.description">{{ first.description }}</p>
      <div class="between"><span>Добавлено</span><b>{{ date(first.created_at) }}</b></div>
      <div class="between"><span>Источник</span><b>{{first.source_title}}</b></div>
      <div class="between"><span>Размер</span><b>{{bytes(first.size)}}</b></div>
      <div v-if="first.width" class="between"><span>Разрешение</span><b>{{first.width}} × {{first.height}}</b></div>
      <div v-if="first.author" class="between"><span>Автор</span><b>{{first.author}}</b></div>
      <div v-if="first.tags.length" class="chips wrap"><span v-for="t in first.tags" :key="t">{{t}}</span></div>
      <a v-if="first.url" class="soft" :href="first.url" target="_blank" rel="noreferrer"><Link2/> Оригинал</a>
      <button v-if="!first.private" class="ghost" @click="showDuplicates">Найти дубликаты в медиатеке</button>
    </div>
    <div v-else-if="sheet==='circle'&&first" class="stack">
      <video class="circle-preview" :src="mediaURL(first.id)" playsinline controls preload="metadata" :key="first.id"
        @loadedmetadata="($event.target as HTMLVideoElement).currentTime=start" @seeked="start=Math.floor(($event.target as HTMLVideoElement).currentTime)"/>
      <div class="two">
        <label>Начало, сек<input type="number" v-model.number="start" min="0" :max="total-1"></label>
        <label>Длина, сек<input type="number" v-model.number="duration" min="1" max="60"></label>
      </div>
      <small>{{ time(start) }} – {{ time(Math.min(total,start+duration)) }} · квадрат по центру кадра</small>
      <button class="primary" :disabled="busy || duration<1 || duration>60 || !Number.isInteger(start) || !Number.isInteger(duration) || start<0 || start>=total" @click="run(()=>sendFiles('video_note',start,duration))"><Send/> Отправить кружочек</button>
    </div>
    <div v-else-if="sheet==='collection'&&editingList" class="menu-block">
      <button class="row" @click="renameList"><Pencil/> Переименовать</button>
      <button class="row" v-if="editingList.kind==='folder'" @click="sheet='moveList'"><FolderInput/> Переместить</button>
      <button class="row" v-else @click="sheet='description'"><Ellipsis/> Изменить описание</button>
      <button class="row danger" @click="sheet='confirmDeleteList'"><Trash2/> Удалить</button>
    </div>
    <div v-else-if="sheet==='confirmDeleteList'||sheet==='trash'" class="stack">
      <p v-if="sheet==='confirmDeleteList'">Файлы сохранятся. Вложенные папки перейдут на уровень выше.</p>
      <p v-else>{{ page==='trash'?'Восстановить выбранные файлы в медиатеке уже не получится.':'Ссылки с этими файлами перестанут работать. Файлы можно будет восстановить в корзине.' }}</p>
      <div class="two"><button class="soft" @click="dismiss">Отмена</button>
        <button class="primary destructive" :disabled="busy" @click="run(()=>sheet==='confirmDeleteList'?deleteList():bulk(page==='trash'?'forget':'trash'))">Удалить</button>
      </div>
    </div>
    <div v-else-if="sheet==='addToPlaylist'||sheet==='listCover'" class="menu-block">
      <button v-if="sheet!=='listCover'" class="row" @click="sheet='newPlaylist'"><Plus/> Создать плейлист</button>
      <button class="row" v-for="p in playlists" :key="p.id" @click="run(()=>add(p.id))"><ListMusic/><span>{{p.title}}</span><small>{{p.count}}</small></button>
    </div>
    <div v-else-if="sheet==='move'||sheet==='moveList'" class="menu-block">
      <button class="row" @click="run(()=>move(null))"><Folder/> Все файлы</button>
      <button v-if="sheet==='move'" class="row" @click="sheet='newFolder'"><Plus/> Создать папку</button>
      <button class="row" v-for="f in folders.filter(f=>sheet==='move'||f.id!==editingList?.id)" :key="f.id" @click="run(()=>move(f.id))"><Folder/><span>{{f.title}}<small v-if="f.parent">{{folders.find(p=>p.id===f.parent)?.title}}</small></span></button>
    </div>
    <ShareEditor v-else-if="sheet==='share'"/>
    <Safe v-else-if="sheet==='hide'" hide-files/>
    <form v-else class="stack" @submit.prevent="run(saveText)">
      <input v-if="sheet!=='description'" :required="sheet!=='tags'" v-model.trim="text" :placeholder="sheet==='tags'?'Через запятую':'Название'" :maxlength="sheet==='tags'?650:sheet==='rename'&&!editing?255:100">
      <small v-if="sheet==='tags'">До 20 тегов по 32 символа. Текущие теги будут заменены.</small>
      <textarea v-if="sheet==='newPlaylist'||sheet==='description'" v-model.trim="details" maxlength="600" placeholder="Описание"></textarea>
      <button class="primary" :disabled="busy">Сохранить</button>
    </form>
  </Modal>
</template>
