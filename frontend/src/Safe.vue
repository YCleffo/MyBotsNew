<script setup lang="ts">
import {ref} from 'vue'
import {LockKeyhole,ShieldCheck} from '@lucide/vue'
import {api,read} from './client'
import {busy,lockSafe,notify,refreshUser,run,user} from './state'
import {bulk} from './library'
const props=defineProps<{hideFiles?:boolean,replace?:boolean}>()
const emit=defineEmits<{done:[]}>()
const pin=ref('')
const confirm=ref('')
const code=ref('')
const recovering=ref(false)
const fresh=ref(!user.value?.vault||!!props.replace)
const error=ref('')
async function recover(){
  const result=await read(api.POST('/api/safe/recover'))
  recovering.value=true;fresh.value=true
  pin.value='';confirm.value=''
  notify(result.message)
}
async function submit(){
  error.value=''
  if(fresh.value&&pin.value!==confirm.value){error.value='PIN не совпадает';return}
  const body={pin:pin.value}
  try{
    if(recovering.value)await read(api.POST('/api/safe/reset',{body:{...body,code:code.value}}))
    else if(fresh.value)await read(api.POST('/api/safe/pin',{body}))
    else await read(api.POST('/api/safe/unlock',{body}))
    pin.value='';confirm.value='';code.value=''
    await refreshUser()
    if(props.hideFiles){await bulk('hide');await lockSafe()}
    emit('done')
  }catch(e){error.value=e instanceof Error?e.message:'Попробуйте ещё раз'}
}
</script>
<template>
  <form :class="['vault-form','stack',{'panel':!hideFiles&&!replace}]" @submit.prevent="run(submit)">
    <span class="symbol"><ShieldCheck v-if="fresh"/><LockKeyhole v-else/></span>
    <h2>{{ recovering?'Сменить PIN':fresh?'Задайте PIN':hideFiles?'Подтвердите перенос':'Открыть сейф' }}</h2>
    <p v-if="recovering">Введите код из чата с ботом и новый PIN.</p>
    <p v-else>Файлы в сейфе скрыты из общей медиатеки. Сейф закрывается через 10 минут или при выходе из раздела.</p>
    <input v-if="recovering" v-model="code" inputmode="numeric" placeholder="8 цифр из Telegram" autocomplete="one-time-code" required pattern="[0-9]{8}" maxlength="8">
    <input type="password" v-model="pin" inputmode="numeric" required pattern="[0-9]{6,12}" maxlength="12" minlength="6" placeholder="PIN от 6 до 12 цифр" :autocomplete="fresh?'new-password':'current-password'">
    <input v-if="fresh" type="password" v-model="confirm" inputmode="numeric" required maxlength="12" placeholder="Повторите PIN" autocomplete="new-password">
    <small class="error" v-if="error">{{error}}</small>
    <small v-if="hideFiles">Активные ссылки на выбранные файлы будут отозваны. Файлы исчезнут из плейлистов.</small>
    <button class="primary" :disabled="busy">{{ hideFiles?'В сейф':replace?'Сохранить PIN':'Открыть' }}</button>
    <button v-if="!fresh||recovering" type="button" class="ghost" @click="run(recover)">{{ recovering?'Запросить код снова':'Забыли PIN?' }}</button>
  </form>
</template>
