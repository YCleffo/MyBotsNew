<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {Download,FileText,Link2,LoaderCircle,LockKeyhole} from '@lucide/vue'
import {api,ApiError,bytes,date,mediaURL,read,type Models} from './client'
import {publicToken} from './state'
const data=ref<Models['PublicShare']>()
const password=ref(''),error=ref(''),prompt=ref(false),loading=ref(true)
async function open(){
  loading.value=true;error.value=''
  try{
    data.value=await read(api.POST('/api/public',{body:{token:publicToken,password:password.value||null}}))
    password.value='';document.title=data.value.name+' · MyBots'
  }catch(e){
    prompt.value=e instanceof ApiError&&e.code==='password'
    error.value=e instanceof Error?e.message:'Проверьте ссылку'
  }finally{loading.value=false}
}
onMounted(open)
</script>
<template>
  <main class="public-view">
    <div class="brand"><img src="/mark.svg" alt="">MyBots</div>
    <div v-if="loading" class="empty"><LoaderCircle class="spin"/></div>
    <form v-else-if="prompt" class="vault-form stack panel" @submit.prevent="open">
      <span class="symbol"><LockKeyhole/></span><h2>Подборка с паролем</h2><p>{{error}}</p>
      <input type="password" v-model="password" required autocomplete="current-password" maxlength="128" aria-label="Пароль">
      <button class="primary">Открыть</button>
    </form>
    <section v-else-if="data" class="stack">
      <h1>{{data.name}}</h1>
      <small>Доступ до {{date(data.expires_at)}}</small>
      <article v-for="f in data.files" :key="f.id" class="panel public-item">
        <img v-if="f.kind==='image'||f.kind==='animation'" :src="mediaURL(f.id,'view',data.id)" loading="lazy" :alt="f.title">
        <video v-else-if="f.kind==='video'" controls playsinline preload="none" :poster="mediaURL(f.id,'thumb',data.id)" :src="mediaURL(f.id,'view',data.id)" :controlslist="data.allow_download?'':'nodownload'"></video>
        <audio v-else-if="f.kind==='audio'" controls preload="none" :src="mediaURL(f.id,'view',data.id)" :controlslist="data.allow_download?'':'nodownload'"></audio>
        <div class="row"><FileText/><div class="grow"><b>{{f.title}}</b><small>{{bytes(f.size)}}</small></div>
          <a v-if="data.allow_download" class="icon" :href="mediaURL(f.id,'download',data.id)" download aria-label="Скачать"><Download/></a>
        </div>
      </article>
    </section>
    <div v-else class="empty"><Link2/><h2>Не удалось открыть ссылку</h2><p>{{error}}</p><button class="soft" @click="open">Повторить</button></div>
  </main>
</template>
