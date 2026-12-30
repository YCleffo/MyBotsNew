interface Bridge {
  initData: string
  initDataUnsafe: { user?: { id: number } }
  colorScheme: 'light'|'dark'
  ready():void
  expand():void
  close():void
  isVersionAtLeast(v:string):boolean
  setHeaderColor(value:string):void
  setBackgroundColor(value:string):void
  setBottomBarColor?(value:string):void
  openTelegramLink(url:string):void
  onEvent(event:string,callback:()=>void):void
  BackButton:{show():void,hide():void,onClick(callback:()=>void):void}
  HapticFeedback?:{selectionChanged():void,notificationOccurred(type:'success'|'error'):void}
}
declare global { interface Window { Telegram?:{WebApp: Bridge} } }

export let telegram:Bridge|undefined
export const embedded = /(?:^|[?#&])tgWebAppData=/.test(location.hash)
export async function connectTelegram() {
  if (!embedded) return
  if (!window.Telegram) {
    await new Promise<void>((resolve, reject)=>{
      const script = document.createElement('script')
      const timeout=window.setTimeout(()=>reject(new Error('Telegram не ответил. Откройте приложение заново.')),10000)
      script.src='https://telegram.org/js/telegram-web-app.js?65'
      script.onload=()=>{clearTimeout(timeout);resolve()}
      script.onerror=()=>{clearTimeout(timeout);reject(new Error('Не удалось загрузить Telegram Web App.'))}
      document.head.append(script)
    })
  }
  telegram=window.Telegram?.WebApp
  if(!telegram?.initData)throw new Error('Нет данных запуска Telegram. Откройте приложение из меню бота.')
  telegram.ready()
  telegram.expand()
}
export function haptic(kind?:'success'|'error') {
  if (!telegram?.isVersionAtLeast('6.1')) return
  if(kind) telegram.HapticFeedback?.notificationOccurred(kind)
  else telegram.HapticFeedback?.selectionChanged()
}
export function syncColors(dark:boolean) {
  const color=dark?'#101018':'#f6f6fb'
  document.documentElement.dataset.theme=dark?'dark':'light'
  document.querySelector('meta[name=theme-color]')?.setAttribute('content',color)
  if(telegram?.isVersionAtLeast('6.9')){
    telegram.setHeaderColor(color)
    telegram.setBackgroundColor(color)
    if(telegram.isVersionAtLeast('7.10')) telegram.setBottomBarColor?.(color)
  }
}
