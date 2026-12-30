<script setup lang="ts">
import {ref} from 'vue'
import {AudioLines, ChevronDown, Ellipsis, Heart, Pause, Play, Repeat, Repeat1, Shuffle, SkipBack, SkipForward, SlidersHorizontal, Volume2, X} from '@lucide/vue'
import {time} from './client'
import {applySound,bands,duration,elapsed,gains,lineup,play,playing,repeat,seek,shuffle,speed,step,stopPlayer,toggle,track,volume,waveform} from './player'
import {sheet,showActions} from './state'
import {setFavorite} from './library'
import Modal from './Modal.vue'
import MediaArt from './MediaArt.vue'
let origin:{x:number,y:number,t:number,v:number}|undefined
const gesture=ref('')
function startGesture(e:PointerEvent){
  origin={x:e.clientX,y:e.clientY,t:elapsed.value,v:volume.value}
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
}
function move(e:PointerEvent){
  if(!origin)return
  const x=e.clientX-origin.x,y=origin.y-e.clientY
  if(Math.abs(x)+Math.abs(y)<8)return
  if(Math.abs(x)>Math.abs(y)){
    seek(origin.t+x/300*Math.min(240,duration.value));gesture.value=time(elapsed.value)
  }else{
    volume.value=Math.min(1,Math.max(0,origin.v+y/140));gesture.value=Math.round(volume.value*100)+'%';applySound()
  }
}
function end(){
  if(origin&&!gesture.value)sheet.value='player'
  origin=undefined;gesture.value=''
}
const presets:Record<string,number[]>={'Ровно':[0,0,0,0,0],'Бас':[6,3,0,0,1],'Речь':[-3,0,4,3,0],'Ясно':[0,-2,1,3,4]}
</script>
<template>
  <template v-if="track">
    <div class="mini-player">
      <button aria-label="Пауза или воспроизведение" class="record" :class="{spinning:playing}" @click="toggle"><MediaArt :file="track"/></button>
      <button class="mini-name" @pointerdown="startGesture" @pointermove="move" @pointerup="end" @pointercancel="origin=undefined;gesture=''" @keydown.enter="sheet='player'">
        <b>{{track.title}}</b><small>{{gesture||track.author||track.source_title}}</small>
      </button>
      <span class="position">{{time(elapsed)}} / {{time(duration)}}</span>
      <button class="icon previous" @click="step(-1)" aria-label="Назад"><SkipBack/></button>
      <button class="icon play" @click="toggle" aria-label="Пауза или воспроизведение"><component :is="playing?Pause:Play" fill="currentColor"/></button>
      <button class="icon" @click="step(1)" aria-label="Далее"><SkipForward/></button>
      <button class="icon" @click="stopPlayer" aria-label="Закрыть плеер"><X/></button>
      <input class="mini-progress" type="range" min="0" :max="duration||1" step=".1" :value="elapsed" :style="{'--at':(elapsed/(duration||1)*100)+'%'}" @input="seek(Number(($event.target as HTMLInputElement).value))" aria-label="Перемотка">
    </div>
    <Modal v-if="sheet==='player'" title="Сейчас играет" @close="sheet=null">
      <div class="full-player stack">
        <div class="disc" :class="{spinning:playing}" @click="toggle"><MediaArt :file="track"/></div>
        <div class="inline">
          <button class="icon" :class="{liked:track.favorite}" aria-label="В избранное" @click="setFavorite(track)"><Heart :fill="track.favorite?'currentColor':'none'"/></button>
          <div class="grow ellipsis"><h3>{{track.title}}</h3><small>{{track.author||track.source_title}}</small></div>
          <button class="icon" aria-label="Действия" @click="showActions(track)"><Ellipsis/></button>
        </div>
        <div v-if="waveform.length" class="wave"><i v-for="(h,i) in waveform" :style="{height:h+'%'}" :key="i"/></div>
        <div>
          <input type="range" min="0" :max="duration||1" step=".1" :value="elapsed" @input="seek(Number(($event.target as HTMLInputElement).value))" aria-label="Позиция">
          <div class="between"><small>{{time(elapsed)}}</small><small>{{time(duration)}}</small></div>
        </div>
        <div class="controls">
          <button aria-label="Случайно" class="icon" :class="{colored:shuffle}" @click="shuffle=!shuffle"><Shuffle/></button>
          <button aria-label="Предыдущий" class="icon" @click="step(-1)"><SkipBack fill="currentColor"/></button>
          <button aria-label="Пауза или воспроизведение" class="icon main-play" @click="toggle"><component :is="playing?Pause:Play" fill="currentColor"/></button>
          <button aria-label="Следующий" class="icon" @click="step(1)"><SkipForward fill="currentColor"/></button>
          <button aria-label="Повтор" class="icon" :class="{colored:repeat!=='off'}" @click="repeat=repeat==='off'?'all':repeat==='all'?'one':'off'"><Repeat1 v-if="repeat==='one'"/><Repeat v-else/></button>
        </div>
        <div class="toolbar"><Volume2/><input type="range" min="0" max="1" step=".01" v-model.number="volume" aria-label="Громкость" @input="applySound"></div>
        <div class="two">
          <button class="soft" @click="sheet='equalizer'"><SlidersHorizontal/> Эквалайзер</button>
          <select aria-label="Скорость" v-model.number="speed" @change="applySound"><option v-for="n in [.5,.75,1,1.25,1.5,1.75,2]" :key="n" :value="n">{{n}}×</option></select>
        </div>
        <div v-if="lineup.length>1" class="menu-block"><button v-for="item in lineup" :key="item.id" class="row" @click="play(item,lineup)">
          <AudioLines v-if="item.id===track.id"/><Play v-else/><span class="ellipsis">{{item.title}}</span><small>{{time((item.duration||0)/1000)}}</small>
        </button></div>
      </div>
    </Modal>
    <Modal v-if="sheet==='equalizer'" title="Эквалайзер" @close="sheet='player'">
      <div class="stack">
        <div class="chips wrap"><button v-for="(values,key) in presets" :key="key" @click="gains=[...values];applySound()">{{key}}</button></div>
        <label v-for="(band,i) in bands" :key="band"><span class="between">{{ band }} Гц <b>{{ gains[i] }} дБ</b></span>
          <input type="range" min="-12" max="12" step=".5" v-model.number="gains[i]" @input="applySound">
        </label>
        <button class="primary" @click="sheet='player'"><ChevronDown/> К плееру</button>
      </div>
    </Modal>
  </template>
</template>
