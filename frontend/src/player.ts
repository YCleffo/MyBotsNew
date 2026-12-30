import {ref,watch} from 'vue'
import {api,mediaURL,read,type Media} from './client'
import {notify,report,savePrefs,sheet,user} from './state'

export const track=ref<Media>()
export const playing=ref(false)
export const elapsed=ref(0)
export const duration=ref(0)
export const lineup=ref<Media[]>([])
export const bands=[60,250,1000,4000,12000]
export const gains=ref([0,0,0,0,0])
export const volume=ref(.8)
export const speed=ref(1)
export const shuffle=ref(false)
export const repeat=ref<'off'|'one'|'all'>('off')
export const waveform=ref<number[]>([])
const audio=new Audio()
audio.preload='metadata'
let context:AudioContext|undefined
let filters:BiquadFilterNode[]=[]
let analyser:AnalyserNode|undefined
let animation=0,lastSaved=0,prefTimer=0
function setup(){
  if(context||!window.AudioContext)return
  context=new AudioContext()
  let node:AudioNode=context.createMediaElementSource(audio)
  filters=bands.map((frequency,i)=>{
    const filter=context!.createBiquadFilter()
    filter.type=i===0?'lowshelf':i===bands.length-1?'highshelf':'peaking'
    filter.frequency.value=frequency;filter.Q.value=1;filter.gain.value=gains.value[i]
    node.connect(filter);node=filter
    return filter
  })
  analyser=context.createAnalyser()
  analyser.fftSize=128
  node.connect(analyser);analyser.connect(context.destination)
}
function spectrum(){
  cancelAnimationFrame(animation)
  if(!playing.value||!analyser||document.hidden||sheet.value!=='player')return
  const buffer=new Uint8Array(analyser.frequencyBinCount)
  analyser.getByteFrequencyData(buffer)
  waveform.value=Array.from(buffer.slice(0,45),v=>Math.max(4,v/2.55))
  animation=requestAnimationFrame(spectrum)
}
watch(sheet,spectrum)
document.addEventListener('visibilitychange',()=>{spectrum();if(document.hidden)savePosition()})
watch(()=>user.value?.id,()=>{
  clearTimeout(prefTimer)
  if(!user.value)return
  const p=user.value.preferences
  volume.value=p.volume/100;audio.volume=volume.value
  speed.value=p.speed;audio.playbackRate=p.speed
  gains.value=[...p.equalizer]
  filters.forEach((filter,i)=>filter.gain.value=gains.value[i])
})
export function applySound(){
  audio.volume=volume.value
  audio.playbackRate=speed.value
  filters.forEach((f,i)=>f.gain.setTargetAtTime(gains.value[i],context!.currentTime,.03))
  clearTimeout(prefTimer)
  prefTimer=window.setTimeout(()=>void savePrefs({volume:Math.round(volume.value*100),speed:speed.value,equalizer:gains.value}).catch(report),550)
}
export function seek(seconds:number){
  if(Number.isFinite(audio.duration)){
    audio.currentTime=Math.max(0,Math.min(seconds,audio.duration))
    elapsed.value=audio.currentTime
  }
}
export function savePosition(){
  if(!track.value||duration.value===0||!user.value)return
  const ms=duration.value-elapsed.value<2?0:Math.round(elapsed.value*1000)
  track.value.resume=ms
  void read(api.POST('/api/library/{asset}/position',{params:{path:{asset:track.value.id}},body:{milliseconds:ms}})).catch(()=>{})
}
async function start(){
  try{
    setup()
    if(context?.state==='suspended')void context.resume()
    await audio.play()
  }catch(e){
    if(!(e instanceof DOMException&&e.name==='AbortError'))notify('Не удалось запустить трек. Проверьте формат или откройте файл.','error')
  }
}
export function pausePlayer(){audio.pause()}
export function toggle(){if(audio.paused)void start();else audio.pause()}
export function stopPlayer(){
  savePosition();audio.pause();audio.removeAttribute('src');audio.load()
  playing.value=false;cancelAnimationFrame(animation)
  track.value=undefined;lineup.value=[];elapsed.value=duration.value=0;waveform.value=[]
  if('mediaSession' in navigator)navigator.mediaSession.metadata=null
  if(sheet.value==='player'||sheet.value==='equalizer')sheet.value=null
}
export async function play(file:Media,items:Media[]){
  if(track.value?.id===file.id){toggle();return}
  savePosition()
  track.value=file
  lineup.value=items.filter(f=>!f.trashed&&!f.private&&(f.kind==='audio'||f.kind==='video'))
  elapsed.value=0;duration.value=0;lastSaved=0
  audio.src=mediaURL(file.id)
  audio.playbackRate=speed.value
  if('mediaSession'in navigator && typeof MediaMetadata!=='undefined'){
    try{
    navigator.mediaSession.metadata=new MediaMetadata({title:file.title,artist:file.author||file.source_title,album:'MyBots'})
    navigator.mediaSession.setActionHandler('previoustrack',()=>step(-1))
    navigator.mediaSession.setActionHandler('nexttrack',()=>step(1))
    }catch{ /* Some WebViews expose only a subset of Media Session actions. */ }
  }
  await start()
}
export function step(direction:number,automatic=false){
  const items=lineup.value
  if(!track.value||!items.length)return
  let i=items.findIndex(f=>f.id===track.value?.id)
  if(automatic && repeat.value==='one'){seek(0);void start();return}
  if(automatic && repeat.value==='off' && !shuffle.value && i===items.length-1){playing.value=false;return}
  if(items.length===1){seek(0);void start();return}
  if(shuffle.value)i+=1+Math.floor(Math.random()*(items.length-1))
  else i+=direction
  void play(items[(i+items.length)%items.length],items)
}
audio.addEventListener('error',()=>{
  if(!track.value||!audio.hasAttribute('src'))return
  playing.value=false
  notify('Не удалось воспроизвести файл. Проверьте сеть или скачайте оригинал.','error')
})
audio.addEventListener('loadedmetadata',()=>{
  duration.value=Number.isFinite(audio.duration)?audio.duration:0
  if(track.value?.resume&&duration.value>track.value.resume/1000+2)seek(track.value.resume/1000)
})
audio.addEventListener('play',()=>{playing.value=true;spectrum()})
audio.addEventListener('pause',()=>{playing.value=false;savePosition()})
audio.addEventListener('timeupdate',()=>{
  elapsed.value=audio.currentTime
  if(Date.now()-lastSaved>15000){savePosition();lastSaved=Date.now()}
})
audio.addEventListener('ended',()=>{savePosition();step(1,true)})
