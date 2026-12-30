<script setup lang="ts">
import {computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch, type Component} from 'vue'
import { ArrowDownToLine, ArrowLeft, Check, ChevronRight, CircleAlert, CircleUserRound,
  Ellipsis, Folder, Heart, Images, Link2, ListMusic, LoaderCircle, LockKeyhole,
  Music2, Plus, Radio, Settings2, ShieldCheck, Trash2, X } from '@lucide/vue'
import {api,ApiError,read} from './client'
import {activeList, back, bot, clearSafe, filterView, folder, go, initialize,
  initializing, isAdmin, lightbox, lockSafe, notification, page, pageNames, pendingFiles, playlist,
  publicToken, queueCount, refreshUser, report, revision, selecting, sheet, user,
  userInitials, type Page} from './state'
import {track,stopPlayer} from './player'
import {resetTransfers} from './uploads'
import Welcome from './Welcome.vue'
import Library from './Library.vue'
import Actions from './Actions.vue'
import Player from './Player.vue'
import Add from './Add.vue'

const PublicView=defineAsyncComponent(()=>import('./PublicView.vue'))
const Viewer=defineAsyncComponent(()=>import('./Viewer.vue'))
const Editor=defineAsyncComponent(()=>import('./Editor.vue'))
const Queue=defineAsyncComponent(()=>import('./Queue.vue'))
const Channels=defineAsyncComponent(()=>import('./Channels.vue'))
const Settings=defineAsyncComponent(()=>import('./Settings.vue'))
const Safe=defineAsyncComponent(()=>import('./Safe.vue'))
const Admin=defineAsyncComponent(()=>import('./Admin.vue'))
const Shares=defineAsyncComponent(()=>import('./Shares.vue'))

const icons:Record<Page,Component>={
  library:Images, files:Folder, music:Music2, playlists:ListMusic, favorites:Heart, queue:ArrowDownToLine,
  safe:LockKeyhole, shares:Link2, channels:Radio, settings:Settings2, menu:Ellipsis, add:Plus,
  admin:ShieldCheck, trash:Trash2,
}
const groups=computed<Page[][]>(()=>[
  ['library','favorites','files','music','playlists'],
  ['queue','channels','shares','safe','trash'],
  isAdmin.value?['settings','admin']:['settings'],
])
const mobile:Page[]=['library','files','add','music','menu']
const library=computed(()=>['library','favorites','files','music','playlists','trash'].includes(page.value) ||
  (page.value==='safe'&&user.value?.unlocked))
const mobilePage=computed(()=>mobile.includes(page.value)?page.value:page.value==='playlists'?'music':'menu')
const components:Partial<Record<Page,Component>>={admin:Admin,settings:Settings,safe:Safe,queue:Queue,channels:Channels,shares:Shares}
const nested=computed(()=>!!activeList.value||filterView.value!=='all')
const pageTitle=computed(()=>activeList.value?.title||(filterView.value==='duplicates'?'Дубликаты':filterView.value==='played'?'Недавние':filterView.value==='albums'?'Альбомы':pageNames[page.value]))
const drag=ref(false)
let interval=0
let pending=false
let last=0
async function tick(){
  if(document.hidden||pending||!user.value?.available||publicToken)return
  pending=true
  try{
    if(user.value.unlocked || Date.now()-last>60000){
      await refreshUser();last=Date.now()
      if(!user.value?.unlocked && page.value==='safe')clearSafe()
    }
    if(page.value!=='queue'){
      const data=await read(api.GET('/api/queue',{params:{query:{active:true}}}))
      const n=data.items.length+data.edits.length
      if(n<queueCount.value&&!sheet.value&&!selecting.value&&!lightbox.value)revision.value++
      queueCount.value=n
    }
  }catch(e){
    if(e instanceof ApiError && (e.status===401||e.code==='blocked'||e.code==='pending'))report(e)
  }
  finally{pending=false}
}
watch(user,(next)=>{
  if(!next?.available){stopPlayer();resetTransfers()}
  if(next?.available&&!interval){
    interval=window.setInterval(tick,12000)
    window.setTimeout(tick,500)
  }
})
function visibility(){
  if(document.hidden && user.value?.unlocked)void lockSafe()
  else if(!document.hidden)void tick()
}
function key(event:KeyboardEvent){
  if(event.key==='Escape' && !publicToken)back()
  if((event.ctrlKey||event.metaKey) && event.key==='k'){
    event.preventDefault();document.querySelector<HTMLInputElement>('.search input')?.focus()
  }
}
function over(e:DragEvent){
  if(user.value?.available&&e.dataTransfer?.types.includes('Files')){e.preventDefault();drag.value=true}
}
function drop(e:DragEvent){
  e.preventDefault();drag.value=false
  if(!user.value?.available||!e.dataTransfer?.files.length)return
  pendingFiles.value=Array.from(e.dataTransfer.files)
  go('add')
}
function routeChanged(event:HashChangeEvent){
  const isLink=(url:string)=>/^#\/(share|login)\//.test(new URL(url).hash)
  if(isLink(event.oldURL)||isLink(event.newURL))location.reload()
}
onMounted(()=>{
  window.addEventListener('hashchange',routeChanged)
  document.addEventListener('visibilitychange',visibility)
  window.addEventListener('keydown',key)
  window.addEventListener('dragover',over)
  window.addEventListener('drop',drop)
  void initialize()
})
onBeforeUnmount(()=>{
  window.removeEventListener('hashchange',routeChanged)
  document.removeEventListener('visibilitychange',visibility)
  window.removeEventListener('keydown',key)
  window.removeEventListener('dragover',over)
  window.removeEventListener('drop',drop)
  clearInterval(interval)
})
</script>
<template>
  <div v-if="initializing" class="loading-app"><img src="/mark.svg" alt="MyBots"><LoaderCircle class="spin"/></div>
  <PublicView v-else-if="publicToken"/>
  <Welcome v-else-if="!user?.available"/>
  <div v-else class="shell" :class="{'has-player':track}">
    <aside class="sidebar">
      <button class="brand" @click="go('library')"><img src="/mark.svg" alt="">MyBots</button>
      <nav aria-label="Разделы">
        <div v-for="(group,i) in groups" :key="i" class="nav-section">
          <button v-for="name in group" :key="name" :class="['nav-item',{current:page===name}]" :aria-current="page===name?'page':undefined" @click="go(name)">
            <component :is="icons[name]"/>{{ pageNames[name] }}
            <span v-if="name==='queue'&&queueCount" class="counter">{{ queueCount }}</span>
          </button>
        </div>
      </nav>
      <button class="identity" @click="go('settings')"><span class="avatar">{{ userInitials }}</span>
        <span><b>{{ user.name }}</b><small>{{ user.owner?'Владелец':user.admin?'Администратор':'@'+(user.username||bot) }}</small></span>
        <ChevronRight :size="16"/>
      </button>
    </aside>
    <main class="workspace">
      <div class="mobile-top">
        <button class="brand" @click="go('library')"><img src="/mark.svg" alt="">MyBots</button>
        <button class="icon" aria-label="Загрузки" @click="go('queue')"><ArrowDownToLine/><span v-if="queueCount" class="dot"/></button>
        <button class="avatar" aria-label="Профиль" @click="go('settings')">{{ userInitials }}</button>
      </div>
      <div v-if="user.maintenance" class="alert">Обслуживание · новые загрузки {{ user.owner?'доступны владельцу':'возобновятся автоматически' }}.</div>
      <div class="page-head">
        <button v-if="nested || page==='add'" aria-label="Назад" class="icon" @click="back"><ArrowLeft/></button>
        <h1>{{ pageTitle }}</h1>
        <div v-if="page==='safe'&&user.unlocked"><button class="soft" @click="lockSafe"><LockKeyhole/> Закрыть</button></div>
        <button v-else-if="page!=='add'" class="primary quick-add" @click="go('add')"><Plus/> Добавить</button>
      </div>
      <Library v-if="library" :key="page+':'+(folder||playlist||'')"/>
      <Add v-show="page==='add'"/>
      <template v-if="page==='menu'">
        <button class="panel profile-line" @click="go('settings')"><span class="avatar big">{{ userInitials }}</span><span><strong>{{ user.name }}</strong><small>{{ user.username?'@'+user.username:'Мой профиль' }}</small></span><CircleUserRound/></button>
        <div v-for="(group,i) in groups" :key="i" class="panel menu-block">
          <button v-for="name in group.filter(item=>!mobile.includes(item))" :key="name" class="row" @click="go(name)">
            <component :is="icons[name]"/><span>{{ pageNames[name] }}</span><ChevronRight/>
          </button>
        </div>
      </template>
      <component :is="components[page]" v-else-if="!library && page!=='add'" :key="page"/>
    </main>
    <nav class="tabs" aria-label="Главное меню">
      <button v-for="name in mobile" :key="name" :aria-label="pageNames[name]" :class="[{current:mobilePage===name},name]" @click="go(name)">
        <span><component :is="icons[name]"/></span>{{ name==='library'?'Медиа':name==='add'?'':pageNames[name] }}
      </button>
    </nav>
    <Player/>
    <Viewer v-if="lightbox" :key="lightbox.id"/>
    <Actions v-if="sheet && !['filters','storage','savedSearch','player','equalizer','edit'].includes(sheet)"/>
    <Editor v-if="sheet==='edit'"/>
    <div v-if="drag" class="dropzone" @dragleave="drag=false"><Plus/> Перетащите файлы сюда</div>
  </div>
  <Teleport to="body">
    <Transition name="toast">
      <div v-if="notification" role="status" :class="['notice',notification.kind]">
        <CircleAlert v-if="notification.kind==='error'"/><Check v-else/>
        <span>{{ notification.text }}</span>
        <button @click="notification=undefined" aria-label="Скрыть"><X :size="16"/></button>
      </div>
    </Transition>
  </Teleport>
</template>
