<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted,ref} from 'vue'
import {ChevronLeft,ChevronRight,Download,Ellipsis,FileText,Heart,Info,Minus,Plus,Scissors,Send,X} from '@lucide/vue'
import {api,bytes,mediaURL,read} from './client'
import {sendFiles,setFavorite} from './library'
import {pausePlayer} from './player'
import {lightbox,run,selected,sheet,showActions,user,visibleFiles,type Sheet} from './state'
const file=lightbox.value!
const index=computed(()=>visibleFiles.value.findIndex(f=>f.id===file.id))
const interactive=!file.private&&!file.trashed
const img=file.kind==='image'||file.kind==='animation'
const zoom=ref(1),failed=ref(false)
const media=ref<HTMLMediaElement>()
let last=0
let startX=0,startY=0,pinch=0,original=1
function next(direction:number){
  const item=visibleFiles.value[index.value+direction]
  if(item)lightbox.value=item
}
function action(name:Sheet){
  selected.value=[file];sheet.value=name
}
function key(e:KeyboardEvent){
  if(sheet.value||e.target instanceof HTMLVideoElement||e.target instanceof HTMLAudioElement)return
  if(e.key==='ArrowLeft')next(-1)
  if(e.key==='ArrowRight')next(1)
}
function start(e:TouchEvent){
  pinch=e.touches.length>1?distance(e):0
  startX=e.touches[0].clientX;startY=e.touches[0].clientY;original=zoom.value
}
function distance(e:TouchEvent){return Math.hypot(e.touches[0].clientX-e.touches[1].clientX,e.touches[0].clientY-e.touches[1].clientY)}
function move(e:TouchEvent){
  if(img&&pinch&&e.touches.length===2){e.preventDefault();zoom.value=Math.max(1,Math.min(4,original*distance(e)/pinch))}
}
function end(e:TouchEvent){
  if(zoom.value>1||pinch||e.changedTouches.length!==1)return
  const dx=startX-e.changedTouches[0].clientX,dy=startY-e.changedTouches[0].clientY
  if(Math.abs(dx)>60&&Math.abs(dx)>2*Math.abs(dy))next(dx>0?1:-1)
}
function metadata(){
  if(!media.value)return
  if(file.resume>0&&file.resume/1000<media.value.duration-2)media.value.currentTime=file.resume/1000
  media.value.playbackRate=user.value?.preferences.speed||1
}
function record(force=false){
  if(!interactive||!media.value||!media.value.currentTime||!Number.isFinite(media.value.duration))return
  if(!force&&Date.now()-last<13000)return
  last=Date.now()
  file.resume=media.value.duration-media.value.currentTime<2?0:Math.floor(media.value.currentTime*1000)
  void read(api.POST('/api/library/{asset}/position',{params:{path:{asset:file.id}},body:{milliseconds:file.resume}})).catch(()=>{})
}
onMounted(()=>{document.body.classList.add('viewing');window.addEventListener('keydown',key)})
onBeforeUnmount(()=>{record(true);document.body.classList.remove('viewing');window.removeEventListener('keydown',key)})
</script>
<template>
  <Teleport to="body">
    <section class="viewer" role="dialog" aria-modal="true" :aria-label="file.title">
      <header><button class="icon" @click="lightbox=undefined" aria-label="Закрыть"><X/></button>
        <span>{{index+1}} / {{ visibleFiles.length }}</span>
        <button class="icon" aria-label="О файле" @click="action('viewInfo')"><Info/></button>
      </header>
      <div class="viewer-media" @touchstart="start" @touchmove="move" @touchend="end">
        <div v-if="failed||file.kind==='document'||file.kind==='unknown'" class="empty">
          <FileText/><h2>{{file.title}}</h2><p>{{failed?'Этот формат не воспроизводится в браузере.':bytes(file.size)}}</p>
          <a class="primary" :href="mediaURL(file.id,'download')" download><Download/> Скачать</a>
        </div>
        <img v-else-if="img" :src="mediaURL(file.id)" :alt="file.title" :style="{width:zoom*100+'%',height:zoom*100+'%'}"
          @dblclick="zoom=zoom===1?2:1" @error="failed=true">
        <component v-else :is="file.kind==='audio'?'audio':'video'" ref="media" :src="mediaURL(file.id)"
          :poster="file.kind==='video'?mediaURL(file.id,'thumb'):undefined" :autoplay="user?.preferences.autoplay"
          playsinline controls preload="metadata" @play="pausePlayer" @loadedmetadata="metadata" @timeupdate="record()" @pause="record(true)" @error="failed=true"/>
      </div>
      <button class="prev icon" v-if="index>0" @click="next(-1)" aria-label="Предыдущий"><ChevronLeft/></button>
      <button class="next icon" v-if="index+1<visibleFiles.length" @click="next(1)" aria-label="Следующий"><ChevronRight/></button>
      <footer>
        <div class="viewer-copy"><b>{{ file.title }}</b><small>{{ file.source_title }} · {{ bytes(file.size) }}</small></div>
        <div class="controls">
          <template v-if="img"><button class="icon" aria-label="Уменьшить" @click="zoom=Math.max(1,zoom-.5)"><Minus/></button>
            <button class="icon" aria-label="Увеличить" @click="zoom=Math.min(4,zoom+.5)"><Plus/></button></template>
          <button v-if="interactive" class="icon" :class="{liked:file.favorite}" @click="setFavorite(file)" aria-label="В избранное"><Heart :fill="file.favorite?'currentColor':'none'"/></button>
          <a class="icon" :href="mediaURL(file.id,'download')" download aria-label="Скачать"><Download/></a>
          <button v-if="interactive&&!['unknown','document'].includes(file.kind)" class="icon" @click="media?.pause();action('edit')" aria-label="Редактировать"><Scissors/></button>
          <button v-if="interactive" class="icon" @click="selected=[file];run(()=>sendFiles('original'))" aria-label="В Telegram"><Send/></button>
          <button class="icon" @click="showActions(file)" aria-label="Другие действия"><Ellipsis/></button>
        </div>
      </footer>
    </section>
  </Teleport>
</template>
