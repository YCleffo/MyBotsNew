import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

export type Models = components['schemas']
export type Media = Models['File']
export type Collection = Models['ListItem']
export type Prefs = Models['Preferences']
export type Filters = Models['Filter']
export type ShareDraft = Models['ShareOptions']
export type User = Models['Viewer']

export const api = createClient<paths>({
  credentials: 'same-origin', headers: { 'X-MyBots': '1' },
})
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message) }
}

export async function read<T>(request: Promise<{data?: T, error?: unknown, response: Response}>): Promise<T> {
  let result
  try { result = await request }
  catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e
    throw new ApiError(0, 'network', 'Нет соединения. Проверьте сеть и повторите.')
  }
  const { data, error, response } = result
  if (!response.ok || data === undefined) {
    const info = error as Partial<Models['ProblemDetail']> | undefined
    throw new ApiError(response.status, info?.code || 'unknown',
      info?.detail || 'Не удалось выполнить запрос. Повторите позже.')
  }
  return data
}

export function mediaURL(id: string, mode: 'view'|'thumb'|'download' = 'view', share?: string) {
  const path = share ? '/api/public/' + share + '/' : '/api/media/'
  return path + id + (mode === 'view' ? '' : '?' + mode + '=true')
}

export function bytes(size: number) {
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ']
  let i = 0
  while (size >= 1024 && i < units.length - 1) { size /= 1024; i++ }
  return size.toLocaleString('ru-RU', { maximumFractionDigits: size >= 10 ? 0 : 1 }) + ' ' + units[i]
}
export function time(seconds: number) {
  const n = Math.floor(Math.max(0, Number.isFinite(seconds) ? seconds : 0))
  const pad = (v: number) => String(v).padStart(2,'0')
  return (n >= 3600 ? Math.floor(n/3600)+':' : '') + pad(Math.floor(n/60)%60) + ':' + pad(n%60)
}
export function date(iso: string, short=false) {
  return new Date(iso).toLocaleString('ru-RU', {
    day: 'numeric', month: 'short', ...(short ? {} : { hour: '2-digit', minute:'2-digit' }),
  })
}
export function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID()
  const a=crypto.getRandomValues(new Uint8Array(16))
  a[6]=(a[6]&15)|64
  a[8]=(a[8]&63)|128
  return Array.from(a,(v,i)=>([4,6,8,10].includes(i)?'-':'')+v.toString(16).padStart(2,'0')).join('')
}
export function filesLabel(n:number) {
  const form=new Intl.PluralRules('ru').select(n)
  return n+' '+(form==='one'?'файл':form==='few'?'файла':'файлов')
}
export function chunks<T>(items:T[],amount:number) {
  return Array.from({length:Math.ceil(items.length/amount)},(_,i)=>items.slice(i*amount,(i+1)*amount))
}
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = filename
  document.body.append(a); a.click(); a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 60000)
}
export async function copy(text: string) {
  try { await navigator.clipboard.writeText(text) }
  catch {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.append(area); area.select()
    const ok=document.execCommand('copy')
    area.remove()
    if(!ok) throw new Error('Выделите текст и скопируйте его вручную.')
  }
}
