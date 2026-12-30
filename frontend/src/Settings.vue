<script setup lang="ts">
import {ref} from 'vue'
import {Check,ChevronRight,Copy,HardDrive,LockKeyhole,LogOut,Moon,Sun,SunMoon} from '@lucide/vue'
import {copy,type Prefs} from './client'
import {bot,busy,go,logout,notify,run,savePrefs,user,userInitials} from './state'
import Modal from './Modal.vue'
import Safe from './Safe.vue'
import Usage from './Usage.vue'
import {speed,applySound} from './player'
const themes=[{mode:'system',label:'Система',icon:SunMoon},{mode:'light',label:'Светлая',icon:Sun},{mode:'dark',label:'Тёмная',icon:Moon}] as const
const options:{key:'as_file'|'auto_circle'|'autoplay'|'keep_links',name:string,help:string}[]=[
  {key:'as_file',name:'Отправлять как файл',help:'Сохранять обычные загрузки в чате как документы.'},
  {key:'auto_circle',name:'Автокружочки',help:'Преобразовывать видео, присланное в личный чат, в кружочек до минуты.'},
  {key:'keep_links',name:'Оставлять ссылки в чате',help:'Если выключено, бот удаляет текстовые сообщения со ссылками из личного чата, когда принимает их в очередь. Вложения остаются.'},
  {key:'autoplay',name:'Автовоспроизведение',help:'Запускать видео при открытии в медиатеке.'},
]
const pinStep=ref(false)
const dialog=ref<'pin'|'usage'|'logout'>()
function save(changes:Partial<Prefs>){void run(()=>savePrefs(changes,'Настройки обновлены'))}
async function closeSession(all:boolean){await logout(all);dialog.value=undefined}
</script>
<template>
  <div v-if="user" class="settings-grid">
    <section class="stack">
      <div class="panel stack section">
        <div class="profile-line"><span class="avatar big">{{userInitials}}</span>
          <div class="grow"><h2>{{ user.name }}</h2><small>{{user.owner?'Владелец':user.admin?'Администратор':'Пользователь'}} · {{user.telegram_id}}</small></div>
          <button class="icon" aria-label="Скопировать идентификатор MyBots" @click="run(async()=>{await copy(user!.id);notify('ID MyBots скопирован')})"><Copy/></button>
        </div>
        <a class="text-link" target="_blank" rel="noopener" :href="'https://t.me/'+bot">Открыть @{{bot}} <ChevronRight/></a>
      </div>
      <div class="panel section stack">
        <h3>Оформление</h3>
        <div class="themes">
          <button v-for="item in themes" :key="item.mode" :class="{active:user.preferences.theme===item.mode}" @click="save({theme:item.mode})">
            <component :is="item.icon"/>{{item.label}}<Check v-if="user.preferences.theme===item.mode" :size="13"/>
          </button>
        </div>
      </div>
      <div class="panel menu-block">
        <button class="row" @click="dialog='usage'"><HardDrive/><span>Обзор памяти</span><ChevronRight/></button>
        <button class="row" @click="pinStep=!!user.unlocked||!user.vault;dialog='pin'"><LockKeyhole/><span>{{user.vault?'Сменить PIN сейфа':'Настроить сейф'}}</span><ChevronRight/></button>
        <button class="row danger" @click="dialog='logout'"><LogOut/><span>Выйти</span><ChevronRight/></button>
      </div>
    </section>
    <section class="panel section stack">
      <h2>Загрузки и плеер</h2>
      <label v-for="o in options" :key="o.key" class="switch"><span>{{o.name}}<small>{{o.help}}</small></span>
        <input type="checkbox" :checked="user.preferences[o.key]" :disabled="busy" @change="save({[o.key]:!user!.preferences[o.key]})">
      </label>
      <label>Скорость воспроизведения<select v-model.number="speed" @change="applySound"><option v-for="s in [.5,.75,1,1.25,1.5,1.75,2]" :value="s" :key="s">{{s}}×</option></select></label>
      <button class="text-link" @click="go('channels')">Публикация в каналы <ChevronRight/></button>
    </section>
  </div>
  <Modal v-if="dialog==='logout'" title="Выйти из MyBots?" @close="dialog=undefined">
    <div class="stack"><p>Для нового входа откройте приложение из меню Telegram.</p>
      <button class="primary" @click="run(()=>closeSession(false))">На этом устройстве</button>
      <button class="soft danger" @click="run(()=>closeSession(true))">На всех устройствах</button>
    </div>
  </Modal>
  <Modal v-if="dialog==='pin'" title="Доступ к сейфу" @close="dialog=undefined">
    <Safe :key="String(pinStep)" :replace="pinStep" @done="()=>{if(!pinStep){pinStep=true;return}dialog=undefined;go('safe');notify('PIN сохранён')}"/>
  </Modal>
  <Usage v-if="dialog==='usage'" @close="dialog=undefined"/>
</template>
