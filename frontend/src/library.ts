import {api,read,type Collection,type Media,type Models,uuid} from './client'
import {changed, editingList, lightbox,loadLists,notify,report,selected,sheet,visibleFiles} from './state'
import {track,stopPlayer} from './player'

export async function setFavorite(file:Media){
  const previous=file.favorite
  file.favorite=!previous
  try{
    await read(api.PATCH('/api/library',{body:{op:previous?'unfavorite':'favorite',ids:[file.id],tags:[]}}))
    for(const f of [...visibleFiles.value,lightbox.value,track.value]){
      if(f?.id===file.id)f.favorite=file.favorite
    }
    notify(file.favorite?'Добавлено в избранное':'Убрано из избранного')
  }catch(err){file.favorite=previous;report(err)}
}
export async function bulk(op:Models['FileUpdate']['op'], extra:Partial<Models['FileUpdate']>={}){
  const ids=selected.value.map(f=>f.id)
  const result=await read(api.PATCH('/api/library',{body:{op,ids,tags:[],...extra}}))
  if(['hide','trash','forget'].includes(op)&&track.value&&ids.includes(track.value.id))stopPlayer()
  changed(result.message)
  await loadLists()
}
export async function sendFiles(kind:Models['SendFiles']['kind'],start=0,duration=60){
  const ids=selected.value.map(f=>f.id)
  await read(api.POST('/api/send',{body:{ids,key:uuid(),kind,start,duration}}))
  changed(kind==='video_note'?'Готовлю кружочек для чата':'Отправляю в личный чат',true)
}
export async function modifyList(key:string,op:Models['ChangeList']['op'],extra:Partial<Models['ChangeList']>={}){
  const result=await read(api.PATCH('/api/collections/{key}',{params:{path:{key}},body:{op,description:'',ids:[],...extra}}))
  await loadLists()
  return result
}
export function listActions(list:Collection){
  editingList.value=list
  sheet.value='collection'
}
export function cover(id:string){
  selected.value=visibleFiles.value.filter(f=>f.id===id)
  sheet.value='listCover'
}
