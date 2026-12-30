import {computed, ref, watch} from 'vue'
import {api, ApiError, read, type Collection, type Media, type Models, type Prefs, type User} from './client'
import {connectTelegram, haptic, syncColors, telegram} from './telegram'

export const pageNames={
  library:'Медиатека', favorites:'Избранное', files:'Файлы', music:'Музыка',
  playlists:'Плейлисты', queue:'Загрузки', safe:'Сейф', trash:'Корзина',
  shares:'Ссылки', channels:'Каналы', settings:'Настройки', admin:'Управление',
  add:'Добавить', menu:'Ещё',
} as const
export type Page=keyof typeof pageNames
export type Sheet='actions'|'newFolder'|'newPlaylist'|'collection'|'addToPlaylist'|'move'|'share'|
  'rename'|'tags'|'trash'|'edit'|'send'|'circle'|'filters'|'storage'|'confirmDeleteList'|
  'player'|'equalizer'|'listCover'|'moveList'|'description'|'hide'|'createShare'|'viewInfo'|'savedSearch'

const initial=new URLSearchParams(location.search).get('page')||'library'
const route=location.hash.match(/^#\/(login|share)\/([^/?#]+)$/)
const ticket=route?.[1]==='login'?route[2]:''
if(ticket) history.replaceState(null,'',location.pathname)
export const publicToken=route?.[1]==='share'?route[2]:''
export const page=ref<Page>('library')
export const sheet=ref<Sheet|null>(null)
export const user=ref<User>()
export const bot=ref('')
export const chunkSize=ref(4*1024*1024)
export const initializing=ref(true)
export const launchError=ref('')
export const sources=ref<Models['Destination'][]>([])
export const lists=ref<Collection[]>([])
export const folders=computed(()=>lists.value.filter(c=>c.kind==='folder'))
export const playlists=computed(()=>lists.value.filter(c=>c.kind==='playlist'))
export const folder=ref<string|null>(null)
export const playlist=ref<string|null>(null)
export const editingList=ref<Collection>()
export const filterView=ref<Models['Filter']['view']>('all')
export const selected=ref<Media[]>([])
export const selecting=ref(false)
export const revision=ref(0)
export const lightbox=ref<Media>()
export const visibleFiles=ref<Media[]>([])
export const queueCount=ref(0)
export const query=ref('')
export const notification=ref<{text:string,kind:'ok'|'error'}>()
export const linkDraft=ref('')
export const pendingFiles=ref<File[]>([])
export const sharedEdit=ref<Models['Share']>()
export const targetFile=ref<string>()
export const busy=ref(false)
export const shareURL=ref('')
export const activeList=computed(()=>lists.value.find(item=>item.id===(folder.value||playlist.value)))
export const isAdmin=computed(()=>!!user.value?.admin)
export const userInitials=computed(()=>user.value?.name.split(/\s+/).slice(0,2).map(s=>s[0]).join('').toUpperCase()||'М')
export const folderPath=computed(()=>{
  const path:Collection[]=[]
  let id=folder.value
  while(id && path.length<1000){
    const item=folders.value.find(f=>f.id===id)
    if(!item)break
    path.unshift(item);id=item.parent??null
  }
  return path
})
let notifyTimer=0
export function notify(text:string,kind:'ok'|'error'='ok'){
  notification.value={text,kind}
  if(kind==='error')haptic('error')
  window.clearTimeout(notifyTimer)
  notifyTimer=window.setTimeout(()=>{notification.value=undefined},kind==='error'?5000:3000)
}
export function report(err:unknown){
  if(err instanceof DOMException && err.name==='AbortError')return
  if(err instanceof ApiError && err.status===401 && !publicToken){ clearUser();launchError.value=err.message }
  if(err instanceof ApiError && err.code==='locked') clearSafe()
  notify(err instanceof Error?err.message:'Не удалось выполнить действие','error')
}
export async function run(work:()=>Promise<unknown>){
  if(busy.value)return
  busy.value=true
  try{await work()}catch(err){report(err)}finally{busy.value=false}
}
export function clearSelection(){ selected.value=[];selecting.value=false }
export function select(file:Media){
  selecting.value=true
  const index=selected.value.findIndex(f=>f.id===file.id)
  if(index>=0)selected.value.splice(index,1)
  else if(selected.value.length<100)selected.value.push(file)
  else notify('Можно выбрать до 100 файлов','error')
  haptic()
}
export function showActions(file:Media){
  selected.value=[file];sheet.value='actions';haptic()
}
export function dismiss(){
  sheet.value=null
  if(!selecting.value)selected.value=[]
}
export function clearSafe(){
  if(user.value)user.value.unlocked=false
  if(page.value==='safe'){
    visibleFiles.value=[];lightbox.value=undefined;query.value=''
    closePanels()
  }
}
function closePanels(){
  sheet.value=null
  clearSelection()
}
export async function lockSafe(){
  if(!user.value?.unlocked)return
  clearSafe()
  try{await read(api.POST('/api/safe/lock'))}catch(e){report(e)}
}
export function go(next:Page,key?:string|null){
  if(next==='admin' && !isAdmin.value)next='library'
  if(page.value==='safe' && next!=='safe')void lockSafe()
  closePanels()
  query.value='';filterView.value='all'
  visibleFiles.value=[];lightbox.value=undefined
  folder.value=next==='files'?key||null:null
  playlist.value=next==='playlists'?key||null:null
  page.value=next
  document.title=pageNames[next]+' · MyBots'
  window.scrollTo({top:0})
  revision.value++
}
export function back(){
  if(sheet.value){dismiss();return}
  if(lightbox.value){lightbox.value=undefined;return}
  if(selecting.value){clearSelection();return}
  if(playlist.value){go('playlists');return}
  if(folder.value){go('files',activeList.value?.parent);return}
  if(filterView.value!=='all'){filterView.value='all';return}
  if(page.value!=='library'){go('library');return}
  telegram?.close()
}
export function changed(message?:string,keepViewer=false){
  closePanels()
  if(!keepViewer)lightbox.value=undefined
  revision.value++
  if(message)notify(message)
}
export async function loadLists(){lists.value=await read(api.GET('/api/collections'))}
export async function refreshUser(){user.value=await read(api.GET('/api/me'))}
export async function refreshWorkspace(){
  if(!user.value?.available)return
  await Promise.all([loadLists(),read(api.GET('/api/sources')).then(data=>sources.value=data)])
  revision.value++
}
export async function savePrefs(changes:Partial<Prefs>,message=''){
  if(!user.value)return
  const next={...user.value.preferences,...changes}
  const prefs=await read(api.PUT('/api/preferences',{body:next}))
  if(user.value)user.value.preferences=prefs
  if(message)notify(message)
}
export function clearUser(){
  user.value=undefined;lists.value=[];sources.value=[];visibleFiles.value=[]
  pendingFiles.value=[];linkDraft.value='';shareURL.value='';sharedEdit.value=undefined
  editingList.value=undefined
  go('library')
}
export async function logout(all=false){
  await read(api.POST('/api/logout',{params:{query:{all_devices:all}}}))
  clearUser(); launchError.value='Вы вышли из MyBots.'
}

const darkQuery=matchMedia('(prefers-color-scheme: dark)')
export function colors(){
  const pref=user.value?.preferences.theme
  const dark=pref==='system'?(telegram?telegram.colorScheme==='dark':darkQuery.matches):pref!=='light'
  syncColors(dark)
}
watch(()=>user.value?.preferences.theme,colors,{immediate:true})
darkQuery.addEventListener('change',colors)
watch([page,sheet,lightbox,selecting,folder,playlist,filterView],()=>{
  if(!telegram?.isVersionAtLeast('6.1'))return
  if(page.value!=='library'||sheet.value||lightbox.value||selecting.value||filterView.value!=='all')telegram.BackButton.show()
  else telegram.BackButton.hide()
})
export async function initialize(){
  initializing.value=true
  launchError.value=''
  try{
    const launch=await read(api.GET('/api/launch'))
    bot.value=launch.bot;chunkSize.value=launch.chunk_size
    if(publicToken)return
    if(!ticket)await connectTelegram()
    if(telegram?.isVersionAtLeast('6.1')){
      telegram.BackButton.onClick(back)
      telegram.onEvent('themeChanged',colors)
    }
    if(ticket)user.value=await read(api.POST('/api/auth',{body:{ticket}}))
    else{
      try{await refreshUser()}
      catch(err){if(!(err instanceof ApiError && err.status===401))throw err}
      if(telegram?.initData && user.value?.telegram_id!==telegram.initDataUnsafe.user?.id){
        user.value=undefined
        user.value=await read(api.POST('/api/auth',{body:{init_data:telegram.initData}}))
      }
    }
    if(user.value?.available){
      go(Object.hasOwn(pageNames,initial)?initial as Page:'library')
      await refreshWorkspace()
    }
  } catch(err) {
    launchError.value=err instanceof Error?err.message:'Проверьте соединение'
    if(user.value)report(err)
  } finally {initializing.value=false;colors()}
}
