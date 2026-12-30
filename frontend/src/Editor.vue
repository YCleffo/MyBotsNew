<script setup lang="ts">
import {computed, ref, watch} from 'vue'
import {ChevronDown,ChevronUp,Film,Play,Plus,Scissors,X} from '@lucide/vue'
import {api,mediaURL,read,time,uuid,type Models} from './client'
import {busy,changed,dismiss,go,run,selected} from './state'
import {bands,pausePlayer} from './player'
import Modal from './Modal.vue'
const file=selected.value[0]
type Edit=Models['Render']
const photo=file.kind==='image'||file.kind==='animation'
const target=ref<Edit['kind']>(photo?'image':file.kind==='audio'?'audio':'video')
const name=ref('')
const start=ref(0),end=ref((file.duration||60000)/1000),length=ref(end.value)
const cuts=ref<Models['Cut'][]>([])
const current=ref(0)
const volume=ref(1),speed=ref(1),mute=ref(false)
const equalizer=ref([0,0,0,0,0])
const rotation=ref<Edit['rotate']>(0),crop=ref<Edit['crop']>('original'),quality=ref<Edit['quality']>('original')
const media=ref<HTMLMediaElement>()
const video=computed(()=>target.value==='video')
const basic=computed(()=>target.value==='video_note'||target.value==='remux')
const sound=computed(()=>file.audio && ['audio','video'].includes(target.value))
const error=ref('')
const duration=computed(()=>cuts.value.length?cuts.value.reduce((s,c)=>s+c.end-c.start,0):end.value-start.value)
const invalid=computed(()=>!photo && target.value!=='remux' && (!Number.isFinite(start.value)||!Number.isFinite(end.value)||start.value<0||end.value>length.value+.05||end.value-start.value<.1||
  target.value==='video_note'&&duration.value>60.001))
function loaded(){
  if(media.value&&Number.isFinite(media.value.duration)){
    length.value=Math.floor(media.value.duration*100)/100
    end.value=target.value==='video_note'?Math.min(60,length.value):length.value
  }
}
function seek(n:number){if(media.value&&Number.isFinite(n))media.value.currentTime=n}
function preview(){
  if(!media.value)return
  media.value.playbackRate=basic.value?1:speed.value
  media.value.volume=basic.value?1:Math.min(1,volume.value)
  media.value.muted=video.value&&mute.value;media.value.currentTime=start.value
  void media.value.play().catch(()=>{error.value='Не удалось воспроизвести фрагмент.'})
}
function progress(){
  if(!media.value)return
  current.value=Math.round(media.value.currentTime*100)/100
  if(current.value>=end.value&&!media.value.paused)media.value.pause()
}
function addCut(){
  if(invalid.value)return
  cuts.value.push({start:start.value,end:end.value})
  if(end.value<length.value-.1){start.value=end.value;end.value=length.value}
}
function swap(i:number,n:number){
  const [c]=cuts.value.splice(i,1)
  cuts.value.splice(i+n,0,c)
}
watch(target,v=>{
  if(v==='remux'||v==='video_note'||v==='image')cuts.value=[]
  if(v==='video_note')end.value=Math.min(start.value+60,length.value)
  if(v==='image')end.value=length.value
  if(v==='remux'){start.value=0;end.value=length.value}
})
async function save(){
  const segments=photo||target.value==='remux'?[]:cuts.value.length?cuts.value:
    start.value===0&&end.value===length.value&&target.value!=='video_note'?[]:[{start:start.value,end:end.value}]
  const edit:Edit={
    key:uuid(),title:name.value,kind:target.value,segments,
    speed:basic.value||target.value==='image'?1:speed.value,volume:sound.value?volume.value:1,
    rotate:basic.value||target.value==='audio'?0:rotation.value,
    crop:basic.value||target.value==='audio'?'original':crop.value,
    quality:video.value?quality.value:'original',mute:video.value&&mute.value,
    equalizer:sound.value?equalizer.value:[0,0,0,0,0],
  }
  const result=await read(api.POST('/api/library/{asset}/render',{params:{path:{asset:file.id}},body:edit}))
  if(result.id){changed('Копия появится в медиатеке после обработки');go('queue')}
}
</script>
<template>
  <Modal title="Редактор" wide @close="dismiss">
    <form class="editor stack" @submit.prevent="run(save)">
      <div class="preview-edit" :class="{'note-crop':target==='video_note'}">
        <img v-if="photo" :src="mediaURL(file.id)" :style="{transform:'rotate('+rotation+'deg)'}" :alt="file.title">
        <component v-else :is="file.kind==='audio'?'audio':'video'" ref="media" :src="mediaURL(file.id)" controls
          :style="{transform:'rotate('+(basic?0:rotation)+'deg)'}" playsinline preload="metadata" @play="pausePlayer" @loadedmetadata="loaded" @timeupdate="progress"
          @error="error='Предпросмотр этого формата недоступен. Можно запустить экспорт.'"/>
      </div>
      <small v-if="error">{{error}}</small>
      <div class="two"><label>Экспорт<select v-model="target">
        <option v-if="file.kind==='video'" value="video">Видео MP4</option>
        <option v-if="!photo&&file.audio" value="audio">Аудио M4A</option>
        <option v-if="file.kind==='video'" value="video_note">Кружочек MP4</option>
        <option v-if="file.kind!=='audio'" value="image">{{photo?'Фото JPEG':'Кадр JPEG'}}</option>
        <option v-if="file.kind==='video'" value="remux">MP4 без перекодирования</option>
      </select></label>
        <label>Название<input v-model="name" maxlength="140" placeholder="Копия"></label>
      </div>
      <template v-if="!photo&&target!=='remux'">
        <div class="between"><b>{{time(start)}} — {{time(end)}}</b><small>{{time(duration/(basic?1:speed))}} на выходе</small></div>
        <div class="timeline" :style="{'--start':(start/length*100)+'%','--end':(end/length*100)+'%'}">
          <input v-model.number="start" aria-label="Начало" type="range" min="0" :max="length" step="0.01" @input="seek(start)">
          <input v-if="target!=='image'" v-model.number="end" aria-label="Конец" type="range" min="0" :max="length" step=".01" @input="seek(end)">
        </div>
        <div class="two">
          <label>Секунда начала<input type="number" min="0" v-model.number="start" :max="length" step=".01" @change="seek(start)"></label>
          <label v-if="target!=='image'">Секунда конца<input type="number" min="0" v-model.number="end" :max="length" step=".01" @change="seek(end)"></label>
          <button v-else type="button" class="soft" @click="start=current">Текущий кадр</button>
        </div>
        <small class="error" v-if="invalid">Проверьте границы отрезка{{target==='video_note'?' (до 60 секунд)':''}}.</small>
        <div class="toolbar" v-if="target!=='image'">
          <button type="button" class="soft" @click="preview" :disabled="invalid"><Play/> Проверить</button>
          <button type="button" v-if="!basic" class="ghost" @click="addCut" :disabled="invalid||cuts.length>=20"><Plus/> В монтаж</button>
        </div>
        <small v-if="cuts.length">В копию войдут только фрагменты ниже, в указанном порядке.</small>
        <div v-for="(cut,i) in cuts" :key="i" class="toolbar">
          <Film/><b class="grow">{{ time(cut.start) }} – {{ time(cut.end) }}</b>
          <button aria-label="Выше" class="icon" type="button" :disabled="i===0" @click="swap(i,-1)"><ChevronUp/></button>
          <button aria-label="Ниже" class="icon" type="button" :disabled="i===cuts.length-1" @click="swap(i,1)"><ChevronDown/></button>
          <button aria-label="Удалить" class="icon" type="button" @click="cuts.splice(i,1)"><X/></button>
        </div>
      </template>
      <div class="two" v-if="video||target==='image'">
        <label>Кадр<select v-model="crop"><option value="original">Исходный</option><option value="square">Квадрат</option><option value="portrait">Портрет 9:16</option><option value="wide">Широкий 16:9</option></select></label>
        <label>Поворот<select v-model.number="rotation"><option v-for="n in [0,90,180,270]" :value="n" :key="n">{{ n }}°</option></select></label>
      </div>
      <div class="two" v-if="!basic&&target!=='image'">
        <label>Скорость<select v-model.number="speed"><option v-for="n in [.5,.75,1,1.25,1.5,1.75,2]" :key="n" :value="n">{{n}}×</option></select></label>
        <label v-if="video">Высота<select v-model="quality"><option value="original">Исходная</option><option v-for="n in ['1080','720','480']" :value="n" :key="n">До {{n}}p</option></select></label>
      </div>
      <template v-if="sound">
        <label v-if="video" class="switch">Убрать звук<input type="checkbox" v-model="mute"></label>
        <label v-if="!mute||!video">Громкость · {{Math.round(volume*100)}}%<input type="range" min="0" max="2" step=".01" v-model.number="volume"></label>
        <details><summary>Эквалайзер при экспорте</summary><label v-for="(hz,i) in bands" :key="hz">{{hz}} Гц · {{equalizer[i]}} дБ<input type="range" min="-12" max="12" v-model.number="equalizer[i]"></label></details>
      </template>
      <small>Исходный файл сохранится. Кадрирование и эквалайзер применяются при экспорте.</small>
      <button class="primary" :disabled="busy||invalid"><Scissors/> Сохранить копию</button>
    </form>
  </Modal>
</template>
