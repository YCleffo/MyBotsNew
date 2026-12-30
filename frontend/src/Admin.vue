<script setup lang="ts">
import {computed,onMounted,ref} from 'vue'
import {ArrowDownToLine,ArrowUpFromLine,Check,ChevronRight,Copy,HardDrive,Inbox,RefreshCw,Search,UserPlus,Users} from '@lucide/vue'
import {api,bytes,copy,date,read,type Models} from './client'
import {busy,notify,refreshUser,report,run,user} from './state'
import Modal from './Modal.vue'
type Member=Models['Person']
type Change=Models['AccessChange']['action']
const summary=ref<Models['Overview']>()
const people=ref<Models['People']>()
const invite=ref<Models['Link']>()
const picked=ref<Member>()
const proposing=ref<Change>()
const section=ref<'status'|'users'|'config'>('status')
const q=ref(''),offset=ref(0),pending=ref(false)
const ops:Record<Change,string>={block:'Заблокировать',remove:'Отключить учётную запись',approve:'Одобрить вход',
  restore:'Восстановить доступ',promote:'Назначить администратором',demote:'Снять права администратора'}
const status:Record<string,string>={pending:'Ожидают',received:'Приняты',running:'В работе',failed:'Ошибки',cancelled:'Отменены',processed:'Обработаны',
  succeeded:'Готовы',leased:'Запуск',retry_wait:'Ожидают повтора',sent:'Отправлены',sending:'Отправляются',queued:'В очереди',accepted:'Приняты'}
const labels:Record<string,string>={maintenance:'Обслуживание',audio_archive:'Архив аудио и ссылок',approval_required:'Вход по одобрению',log_level:'Журнал'}
const settings: {name:'maintenance'|'approval_required'|'audio_archive',hint:string}[]=[
  {name:'approval_required',hint:'При включении свободный вход закроется. Доступ останется у одобренных пользователей.'},
  {name:'maintenance',hint:'Новые запросы пользователей подождут до выключения режима. Владелец продолжает пользоваться загрузками.'},
  {name:'audio_archive',hint:'Сохранять присланное аудио и закладки музыкальных сервисов.'},
]
const allowed=computed<Change[]>(()=>{
  const m=picked.value
  if(!m||m.owner||m.id===user.value?.id||m.admin&&!user.value?.owner)return []
  if(m.status!=='active')return ['restore']
  const changes:Change[]=m.approved?[]:['approve']
  if(user.value?.owner)changes.push(m.admin?'demote':'promote')
  changes.push('block')
  if(user.value?.owner)changes.push('remove')
  return changes
})
function eventTitle(event:string){
  const [type,key,value]=event.split('.')
  if(type==='policy')return (labels[key]||key)+' · '+(value==='true'?'вкл.':value==='false'?'выкл.':value)
  if(type==='member')return ops[key as Change]||key
  return ({'safe.setup':'Настроен сейф','safe.reset':'Изменён PIN','invite.accepted':'Принято приглашение'} as Record<string,string>)[event]||event
}
async function load(){
  summary.value=await read(api.GET('/api/admin'))
  if(section.value==='users')await loadUsers(offset.value)
}
async function loadUsers(next=0){
  people.value=await read(api.GET('/api/admin/people',{params:{query:{q:q.value,offset:next,pending:pending.value}}}))
  offset.value=next
}
async function update(body:Models['ChangePolicy']){
  await read(api.PATCH('/api/admin',{body}));await refreshUser();await load();notify('Настройки сохранены')
}
async function changeMember(){
  if(!picked.value||!proposing.value)return
  const result=await read(api.POST('/api/admin/people/{user_id}',{params:{path:{user_id:picked.value.id}},body:{action:proposing.value}}))
  picked.value=undefined;proposing.value=undefined;notify(result.message);await load()
}
async function createInvite(){invite.value=await read(api.POST('/api/admin/invite'))}
onMounted(()=>void load().catch(report))
</script>
<template>
  <div class="toolbar">
    <div class="chips scroll-x">
      <button :class="{active:section==='status'}" @click="section='status'">Обзор</button>
      <button :class="{active:section==='users'}" @click="section='users';run(()=>loadUsers())">Люди</button>
      <button :class="{active:section==='config'}" @click="section='config'">Бот</button>
    </div>
    <button aria-label="Обновить" class="icon boxed" @click="run(load)"><RefreshCw :class="{spin:busy}"/></button>
  </div>
  <section v-if="summary" class="stack admin">
    <template v-if="section==='status'">
      <div class="metrics">
        <div class="metric panel"><Users/><small>Пользователи</small><strong>{{summary.users}}</strong><small>Активны {{summary.active}} · Заявки {{summary.pending}}</small></div>
        <div class="metric panel"><HardDrive/><small>Медиатека</small><strong>{{bytes(summary.size)}}</strong><small>Файлов {{summary.files}}</small></div>
        <div class="metric panel"><Inbox/><small>Отложено</small><strong>{{summary.deferred}}</strong><small>{{summary.policy.maintenance?'Обслуживание':'Приём открыт'}}</small></div>
      </div>
      <h2>Telegram · за сутки</h2>
      <div class="settings-grid">
        <div v-for="key in (['inbox','outbox'] as const)" :key="key" class="panel stack section">
          <h3 class="inline"><component :is="key==='inbox'?ArrowDownToLine:ArrowUpFromLine"/>{{key==='inbox'?'Входящие':'Исходящие'}}</h3>
          <small v-if="summary[key==='inbox'?'last_received':'last_sent']">Последнее · {{date(summary[key==='inbox'?'last_received':'last_sent']!)}}</small>
          <small v-if="!Object.keys(summary[key]).length">Нет сообщений</small>
          <div class="between" v-for="(n,k) in summary[key]" :key="k"><span>{{status[k]||k}}</span><b>{{n}}</b></div>
        </div>
      </div>
      <small>Включая незавершённые операции за предыдущие дни.</small>
      <div class="panel section stack">
        <h3>Задачи</h3>
        <div v-if="!Object.keys(summary.jobs).length"><small>Очередь пуста</small></div>
        <div class="between" v-for="(n,k) in summary.jobs" :key="k"><span>{{status[k]||k}}</span><b>{{n}}</b></div>
      </div>
      <div class="panel section stack">
        <h3>Профили доступа</h3>
        <div v-for="s in summary.profiles" :key="s.source">
          <div class="between"><b>{{s.source==='instagram'?'Instagram':'YouTube'}}</b><span>{{s.usable}} из {{s.count}} доступны</span></div>
          <small>Пауза {{s.cooldown}} · Карантин {{s.quarantined}} · Неактивны {{s.invalid}}</small>
        </div>
        <small>Проверяются локальные файлы. Статус входа на сайте может отличаться.</small>
      </div>
      <div class="panel section stack" v-if="summary.events.length"><h3>Последние действия</h3>
        <div class="between" v-for="(event,i) in summary.events" :key="i"><span>{{eventTitle(event.action)}}</span><small>{{event.name}} · {{date(event.at)}}</small></div>
      </div>
    </template>
    <template v-if="section==='users'">
      <form class="toolbar" @submit.prevent="run(()=>loadUsers())">
        <div class="search"><Search/><input type="search" v-model.trim="q" maxlength="120" placeholder="Имя или Telegram ID"></div>
        <button class="soft">Найти</button>
      </form>
      <div class="between">
        <button class="ghost" :class="{colored:pending}" @click="pending=!pending;run(()=>loadUsers())"><Check v-if="pending"/> Заявки</button>
        <button class="primary" @click="run(createInvite)"><UserPlus/> Пригласить</button>
      </div>
      <template v-if="people">
        <small>Найдено {{people.total}}</small>
        <div v-if="people.users.length" class="panel menu-block">
          <button v-for="m in people.users" :key="m.id" class="row" @click="picked=m;proposing=undefined">
            <span class="avatar">{{m.name.slice(0,1)}}</span><span><b>{{m.name}}</b><small>{{m.username?'@'+m.username+' · ':''}}{{m.telegram_id}}</small></span>
            <small>{{m.owner?'Владелец':m.admin?'Админ':m.status!=='active'?'Закрыт':m.approved||!summary.policy.approval_required?'Активен':'Ожидает'}}</small><ChevronRight/>
          </button>
        </div>
        <div class="between"><button class="ghost" :disabled="offset===0" @click="run(()=>loadUsers(offset-30))">Назад</button>
          <button class="ghost" :disabled="offset+30>=people.total" @click="run(()=>loadUsers(offset+30))">Далее</button></div>
      </template>
    </template>
    <div v-if="section==='config'" class="panel section stack">
      <h2>@{{ user?.bot }}</h2><small v-if="!user?.owner">Изменения доступны владельцу.</small>
      <label v-for="s in settings" :key="s.name" class="switch">
        <span>{{labels[s.name]}}<small>{{s.hint}}</small></span>
        <input type="checkbox" :disabled="busy||!user?.owner" :checked="summary.policy[s.name]"
          @change="run(()=>update({[s.name]:!summary!.policy[s.name]}))">
      </label>
      <label>Уровень журнала<select :value="summary.policy.log_level" :disabled="busy||!user?.owner"
          @change="run(()=>update({log_level:Number(($event.target as HTMLSelectElement).value)}))">
        <option :value="0">Только ошибки</option><option :value="1">Предупреждения</option>
        <option :value="2">Обычный</option><option :value="3">Подробный</option>
      </select></label>
    </div>
  </section>
  <Modal v-if="invite" title="Одноразовое приглашение" @close="invite=undefined">
    <div class="stack"><p>Действует до {{date(invite.expires_at)}}. Приглашение разрешает вход, когда включено одобрение.</p>
      <input readonly :value="invite.url" @focus="($event.target as HTMLInputElement).select()">
      <button class="primary" @click="run(async()=>{await copy(invite!.url);notify('Приглашение скопировано')})"><Copy/> Скопировать</button></div>
  </Modal>
  <Modal v-if="picked" :title="picked.name" @close="picked=undefined">
    <div class="stack"><small>{{picked.telegram_id}} · {{date(picked.last_seen)}}</small>
      <p>Загрузок {{picked.downloads}} · Файлов {{picked.files}} · {{bytes(picked.size)}}</p>
      <div v-if="!proposing" class="menu-block"><button class="row" v-for="op in allowed" :key="op" :class="{danger:['block','remove'].includes(op)}" @click="proposing=op">{{ops[op]}}</button></div>
      <template v-else><p>{{ops[proposing]}} для пользователя {{picked.name}}?</p>
        <small v-if="['block','remove'].includes(proposing)">Активные задачи будут остановлены, сессии и ссылки отозваны. Данные сохранятся.</small>
        <div class="two"><button class="soft" @click="proposing=undefined">Отмена</button><button class="primary" :disabled="busy" @click="run(changeMember)">Подтвердить</button></div>
      </template>
    </div>
  </Modal>
</template>
