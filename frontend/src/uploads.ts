import {ref,type Ref} from 'vue'
import {api,ApiError,read,type Models} from './client'
import {chunkSize,loadLists,notify,revision,user} from './state'

export interface Transfer {
  file:File
  folder:string|null
  progress:number
  cancel:boolean
  status:'waiting'|'uploading'|'failed'|'done'|'cancelled'
  message?:string
  id?:string
  asset?:string
}
export const transfers:Ref<Transfer[]>=ref([])
let sending=false
let controller:AbortController|undefined
export function enqueue(files:File[],folder:string|null){
  for(const file of files){
    if(!file.size||file.size>(user.value?.upload_limit||0)){notify(file.name+' — проверьте размер файла','error');continue}
    transfers.value.push({file,folder,progress:0,cancel:false,status:'waiting'})
  }
  void process()
}
export function retry(item:Transfer){item.status='waiting';item.message=undefined;item.cancel=false;void process()}
export function cancel(item:Transfer){
  item.cancel=true
  if(item.status==='uploading')controller?.abort()
  else if(item.id)void read(api.DELETE('/api/uploads/{key}',{params:{path:{key:item.id}}})).catch(()=>{})
  item.status='cancelled'
}
export function resetTransfers(){
  for(const item of transfers.value)if(item.status==='uploading'||item.status==='waiting')cancel(item)
  transfers.value=[]
}
async function fingerprint(item:Transfer){
  const data=new Blob([user.value?.id||'',item.folder||'',item.file.name,String(item.file.size),String(item.file.lastModified),
    item.file.slice(0,65536),item.file.slice(-65536)])
  const hash=await crypto.subtle.digest('SHA-256',await data.arrayBuffer())
  return 'mybots.file.'+Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('')
}
async function transfer(item:Transfer){
  item.status='uploading'
  const resumeKey=await fingerprint(item)
  if(item.cancel)return
  try{item.id=item.id||localStorage.getItem(resumeKey)||undefined}catch{ /* private mode */ }
  let current:Models['Upload']|undefined
  if(item.id){
    try{current=await read(api.GET('/api/uploads/{key}',{params:{path:{key:item.id}}}))}
    catch(e){if(!(e instanceof ApiError&&e.status===404))throw e}
  }
  if(item.cancel)return
  if(!current){
    current=await read(api.POST('/api/uploads',{body:{name:item.file.name.slice(0,220),size:item.file.size,folder:item.folder}}))
    item.id=current.id
    try{localStorage.setItem(resumeKey,current.id)}catch{ /* retry in this page */ }
  }
  const key=current.id
  let attempts=0
  try{
    while(current.received<item.file.size&&!item.cancel){
      const offset:number=current.received
      controller=new AbortController()
      try{
        current=await read(api.PUT('/api/uploads/{key}',{
          params:{path:{key},query:{offset}},body:item.file.slice(offset,offset+chunkSize.value),
          bodySerializer:blob=>blob,headers:{'Content-Type':'application/octet-stream'},signal:controller.signal,
        }))
        attempts=0
      }catch(e){
        if(item.cancel)return
        if(e instanceof ApiError&&e.status===410){
          void read(api.DELETE('/api/uploads/{key}',{params:{path:{key}}})).catch(()=>{})
          item.id=undefined;item.progress=0
          try{localStorage.removeItem(resumeKey)}catch{ /* storage disabled */ }
          throw e
        }
        if(++attempts>3||!(e instanceof ApiError)||![0,409,502,503,504].includes(e.status))throw e
        await new Promise(r=>setTimeout(r,1000*attempts))
        current=await read(api.GET('/api/uploads/{key}',{params:{path:{key}}}))
      }
      item.progress=Math.round(current.received/item.file.size*100)
    }
    if(item.cancel)return
    if(!current.asset)throw new Error('Повторите загрузку')
    item.status='done';item.asset=current.asset
    revision.value++
  }finally{
    if(item.cancel||item.status==='done'){
      if(item.cancel)void read(api.DELETE('/api/uploads/{key}',{params:{path:{key}}})).catch(()=>{})
      try{localStorage.removeItem(resumeKey)}catch{ /* no local storage */ }
    }
  }
}
async function process(){
  if(sending)return
  sending=true
  try{
    let completed=0
    while(true){
      const item=transfers.value.find(t=>t.status==='waiting')
      if(!item)break
      try{
        await transfer(item)
        if(item.asset)completed++
      }catch(e){
        if(!item.cancel){item.status='failed';item.message=e instanceof Error?e.message:'Ошибка загрузки'}
      }
    }
    if(completed&&user.value){
      void loadLists().catch(()=>{})
      notify('Загрузка с устройства завершена')
    }
  }finally{sending=false;controller=undefined}
}
