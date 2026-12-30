<script setup lang="ts">
import {ref} from 'vue'
import {ArrowUpRight, Check, ChevronDown, Copy, Monitor, RefreshCw, Send} from '@lucide/vue'
import {copy} from './client'
import {bot, initialize, launchError, notify, report, user} from './state'
import StudioArt from './StudioArt.vue'
const details=ref(false)
const copied=ref(false)
async function command(){
  try{await copy('/browser');copied.value=true;notify('Команда скопирована')}
  catch(err){report(err)}
}
</script>
<template>
  <main class="gate">
    <div class="gate-top"><div class="brand"><img src="/mark.svg" alt="">MyBots</div>
      <a v-if="bot" :href="'https://t.me/'+bot" class="handle" target="_blank" rel="noopener">@{{ bot }} <ArrowUpRight :size="15"/></a>
    </div>
    <div class="gate-body">
      <div class="gate-copy">
        <h1 v-if="user">Заявка <em>отправлена</em></h1>
        <h1 v-else>Ваша медиатека<br><em>в Telegram</em></h1>
        <p v-if="user">Администратор получил заявку. После одобрения обновите страницу.</p>
        <p v-else>Сохраняйте видео и фото, собирайте плейлисты и делайте кружочки из любимых моментов.</p>
        <div v-if="launchError" class="alert">{{ launchError }}</div>
        <a v-if="bot && !user" :href="'https://t.me/'+bot+'?start=app'" class="primary large" target="_blank" rel="noopener">
          <Send :size="20"/> Открыть в Telegram
        </a>
        <button v-else class="primary large" @click="initialize"><RefreshCw :size="18"/> Обновить</button>
        <button v-if="!user && bot" class="gate-help" :aria-expanded="details" @click="details=!details">
          <Monitor :size="17"/> Войти в браузере <ChevronDown :class="{flipped:details}" :size="16"/>
        </button>
        <div v-if="details" class="ticket-help">
          В личном чате отправьте боту команду и откройте полученную ссылку в браузере. Она действует 5 минут.
          <button class="command" @click="command">/browser <Check v-if="copied" :size="17"/><Copy v-else :size="17"/></button>
        </div>
      </div>
      <div class="illustration"><StudioArt/></div>
    </div>
  </main>
</template>
