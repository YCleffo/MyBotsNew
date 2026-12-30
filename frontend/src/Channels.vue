<script setup lang="ts">
import {onMounted,ref,watch} from 'vue'
import {Link2,Pause,Play,Radio,Trash2} from '@lucide/vue'
import {api,read,type Models} from './client'
import {busy,notify,report,run,sources} from './state'
import Modal from './Modal.vue'
const rows=ref<Models['Channel'][]>([])
const target=ref(''),source=ref('youtube')
const confirm=ref<Models['Channel']>()
const loading=ref(true),error=ref('')
watch(sources,options=>{
  if(!options.some(s=>s.key===source.value))source.value=options[0]?.key||''
},{immediate:true})
async function load(){
  loading.value=true;error.value=''
  try{rows.value=await read(api.GET('/api/channels'))}
  catch(e){error.value=e instanceof Error?e.message:'Ошибка загрузки';report(e)}
  finally{loading.value=false}
}
async function change(op:Models['ChannelAction']['op'],key:string){
  const result=await read(api.POST('/api/channels',{body:{op,source:key,target:op==='bind'?target.value.trim():null}}))
  confirm.value=undefined
  if(op==='bind')target.value=''
  notify(result.message)
  await load()
}
onMounted(load)
</script>
<template>
  <div class="add-layout">
    <section class="stack">
      <div v-if="error" class="alert" role="alert">{{error}} <button class="text-link" @click="load">Повторить</button></div>
      <small v-else-if="loading" role="status">Загружаем каналы…</small>
      <div v-else-if="!rows.length" class="panel empty"><Radio/><h2>Канал для каждого источника</h2><p>Публикуйте копии новых загрузок из личного чата. Для разных сайтов можно выбрать разные каналы.</p></div>
      <div class="panel channel" v-for="c in rows" :key="c.key">
        <div class="row"><Radio :class="{colored:c.enabled}"/><span><b>{{ c.source }}</b><small>{{ c.title }}</small></span>
          <label class="switch"><input type="checkbox" :aria-label="'Публикация '+c.source" :checked="c.enabled" @change="($event.target as HTMLInputElement).checked=c.enabled;run(()=>change(c.enabled?'disable':'enable',c.key))" :disabled="busy"></label>
          <button class="icon" aria-label="Отвязать" @click="confirm=c"><Trash2/></button>
        </div>
        <small v-if="c.last_status==='failed'" class="error">Последняя отправка не удалась. Проверьте права в канале.</small>
      </div>
      <div v-if="rows.length>1" class="toolbar">
        <button class="soft" @click="run(()=>change('disable',''))"><Pause/> Все на паузу</button>
        <button class="ghost" @click="run(()=>change('enable',''))"><Play/> Включить все</button>
      </div>
    </section>
    <form class="panel stack add-panel" @submit.prevent="run(()=>change('bind',source))">
      <h2>Привязать канал</h2>
      <label>Источник<select v-model="source"><option v-for="s in sources" :key="s.key" :value="s.key">{{s.name}}{{s.links_only?' · ссылки':''}}</option></select></label>
      <label>Канал<input type="text" v-model.trim="target" placeholder="@channel или -100…" required maxlength="64"></label>
      <small>У вас и бота должно быть право на публикацию. Для закрытого канала можно ответить командой <b>/bind {{source}}</b> на пересланный боту пост.</small>
      <small v-if="rows.some(c=>c.key===source)" class="alert">Это заменит текущую привязку для выбранного источника.</small>
      <button class="primary" :disabled="busy||!source||!target"><Link2/> Проверить и привязать</button>
      <small>После привязки публикация выключена. Если включить её, канал получит новые файлы с подписью и ссылкой на источник. Личные загрузки с устройства остаются в медиатеке.</small>
    </form>
  </div>
  <Modal v-if="confirm" title="Отвязать канал?" @close="confirm=undefined">
    <div class="stack"><p>{{confirm.source}} · {{confirm.title}}. Ранее опубликованные сообщения останутся в канале.</p>
    <button class="primary destructive" @click="run(()=>change('unbind',confirm!.key))">Отвязать</button></div>
  </Modal>
</template>
