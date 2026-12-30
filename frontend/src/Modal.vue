<script setup lang="ts">
import {onBeforeUnmount, onMounted, ref} from 'vue'
import {X} from '@lucide/vue'
import {closeDialog,notification} from './state'
defineProps<{title:string,wide?:boolean}>()
const emit=defineEmits<{close:[]}>()
const modal=ref<HTMLElement>()
let previous:HTMLElement|null
const close=()=>emit('close')
onMounted(()=>{
  if(notification.value?.kind==='ok')notification.value=undefined
  closeDialog.value=close
  previous=document.activeElement as HTMLElement|null
  document.body.classList.add('modal-open')
  modal.value?.focus({preventScroll:true})
})
onBeforeUnmount(()=>{
  if(closeDialog.value===close){
    closeDialog.value=null
    document.body.classList.remove('modal-open')
  }
  previous?.focus({preventScroll:true})
})
function trap(event:KeyboardEvent){
  if(!modal.value)return
  const items=Array.from(modal.value.querySelectorAll<HTMLElement>('button:not([disabled]),a,input,select,textarea')).filter(el=>el.offsetParent)
  if(!items.length)return
  const index=items.indexOf(document.activeElement as HTMLElement)
  if(event.shiftKey && index<=0){event.preventDefault();items.at(-1)?.focus()}
  if(!event.shiftKey && index===items.length-1){event.preventDefault();items[0]?.focus()}
}
</script>
<template>
  <Teleport to="body">
    <div class="veil" @click.self="emit('close')">
      <section :class="['modal',{wide}]" ref="modal" role="dialog" aria-modal="true" :aria-label="title" tabindex="-1" @keydown.tab="trap">
        <header><h2>{{ title }}</h2><button aria-label="Закрыть" class="icon" @click="emit('close')"><X/></button></header>
        <div class="sheet-content"><slot/></div>
      </section>
    </div>
  </Teleport>
</template>
