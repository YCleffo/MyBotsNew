<script setup lang="ts">
import {ref} from 'vue'
import {Copy, Link2} from '@lucide/vue'
import {api,copy,read,type ShareDraft} from './client'
import {busy,notify,run,selected,shareURL,sharedEdit,revision} from './state'
const editing=sharedEdit.value
const name=ref(editing?.name||selected.value[0]?.title.slice(0,120)||'Подборка')
const hours=ref(24)
const password=ref('')
const views=ref<number|string>(editing?.max_views||'')
const allow=ref(editing?.allow_download||false)
const protect=ref(false)
shareURL.value=''
async function save(){
  const settings:ShareDraft={
    name:name.value,expires_hours:hours.value,allow_download:allow.value,
    max_views:views.value?Number(views.value):null,password:protect.value?password.value:null,
  }
  const item=editing?await read(api.PUT('/api/shares/{key}',{params:{path:{key:editing.id}},body:settings})):
    await read(api.POST('/api/shares',{body:{...settings,ids:selected.value.map(f=>f.id)}}))
  shareURL.value=item.url;revision.value++
}
</script>
<template>
  <section v-if="shareURL" class="stack">
    <span class="symbol"><Link2/></span>
    <h3>Ссылка готова</h3><p>Передайте её получателю. Доступ можно отозвать в разделе «Ссылки».</p>
    <input readonly aria-label="Публичная ссылка" :value="shareURL" @focus="($event.target as HTMLInputElement).select()">
    <button class="primary" @click="run(async()=>{await copy(shareURL);notify('Ссылка скопирована')})"><Copy/> Скопировать ссылку</button>
  </section>
  <form v-else class="stack" @submit.prevent="run(save)">
    <label>Название<input v-model.trim="name" required maxlength="120"></label>
    <div class="two">
      <label>Срок действия<select v-model.number="hours"><option :value="1">1 час</option><option :value="24">1 день</option><option :value="168">7 дней</option><option :value="720">30 дней</option></select></label>
      <label>Просмотры<input v-model="views" type="number" inputmode="numeric" min="1" max="10000" placeholder="Без лимита"></label>
    </div>
    <label class="switch">{{ editing?.protected?'Заменить пароль':'Защитить паролем' }}<input type="checkbox" v-model="protect"></label>
    <input v-if="protect" v-model="password" type="password" placeholder="От 6 символов" required minlength="6" maxlength="128" autocomplete="new-password">
    <label class="switch">Разрешить скачивание<input type="checkbox" v-model="allow"></label>
    <small v-if="editing">Будет создан новый адрес. Старый перестанет работать. Счётчик просмотров обнулится.</small>
    <small v-else>Открыть смогут все, у кого есть ссылка{{ protect?' и пароль':'' }}. Без скачивания доступны фото, аудио и видео в плеере.</small>
    <button class="primary" :disabled="busy||(!allow&&!editing&&selected.some(f=>f.kind==='document'||f.kind==='unknown'))"><Link2/> {{ editing?'Обновить ссылку':'Создать ссылку' }}</button>
    <small v-if="!allow&&selected.some(f=>f.kind==='document'||f.kind==='unknown')">Для документов требуется разрешить скачивание.</small>
  </form>
</template>
