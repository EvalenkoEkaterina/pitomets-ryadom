import type { Pet } from '../types/pet'
import { fetchApi } from './fetchApi'

const API_URL = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')

async function apiError(response: Response): Promise<Error> {
  const body = await response.json().catch(() => null)
  if (typeof body?.detail === 'string' && body.detail.trim()) {
    return new Error(body.detail)
  }
  if (Array.isArray(body?.detail) && body.detail.length > 0) {
    const details = body.detail.map((item: { loc?: string[]; msg?: string } | null) => {
      const field = Array.isArray(item?.loc)
        ? item.loc.filter((part) => part !== 'body').join('.')
        : ''
      return `${field || 'Поле'}: ${item?.msg || 'неверное значение'}`
    })
    return new Error(details.join('; '))
  }
  return new Error(`Не удалось выполнить запрос (HTTP ${response.status}). Попробуйте ещё раз.`)
}

export async function getPets(
  reportType: string | null,
  species: string | null
): Promise<Pet[]> {
  const params = new URLSearchParams()

  if (reportType === 'found' || reportType === 'lost') {
    params.set('report_type', reportType)
  }
  if (species === 'cat' || species === 'dog') {
    params.set('species', species)
  }
  const query = params.toString()
  const url = `${API_URL}/api/pets${query ? `?${query}` : ''}`

  const response = await fetchApi(url)

  if (!response.ok) {
    throw await apiError(response)
  }

  const pets: Pet[] = await response.json()

  return pets
}
export async function getPet(id: string): Promise<Pet | null> {
  const response = await fetchApi(
    `${API_URL}/api/pets/${encodeURIComponent(id)}`
  )

  if (response.status === 404) {
    return null
  }

  if (!response.ok) {
    throw await apiError(response)
  }

  const pet: Pet = await response.json()

  return pet
}
export type NewPet = {
  name: string
  species: string
  street: string
  report_type: 'lost' | 'found'
  comment: string
  contact_email: string
  contact_phone: string
  latitude?: number
  longitude?: number
  photo: File | null
}

export type PetUpdate = Partial<Pick<NewPet, 'name' | 'species' | 'street' | 'comment' | 'contact_email' | 'contact_phone' | 'latitude' | 'longitude'>> & { breed?: string }

async function ownerRequest(path: string, token: string, options?: RequestInit) {
  const response = await fetchApi(`${API_URL}/api/${path}`, {
    ...options,
    headers: { Authorization: `Bearer ${token}`, ...(options?.headers || {}) },
  })
  if (!response.ok) {
    const error = await apiError(response)
    throw new Error(`HTTP ${response.status}: ${error.message}`)
  }
  return response.json()
}

export async function getMyPets(token: string, signal?: AbortSignal): Promise<Pet[]> {
  const result = await ownerRequest('my-pets', token, { signal })
  if (!Array.isArray(result)) throw new Error('Сервер вернул неожиданный формат списка объявлений.')
  return result
}

export async function updatePet(id: number, data: PetUpdate, token: string): Promise<Pet> {
  const result = await ownerRequest(`pets/${id}`, token, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
  if (!result?.data || typeof result.data.id !== 'number') throw new Error('Сервер не вернул обновлённое объявление.')
  return result.data
}

export async function finishPet(id: number, token: string): Promise<Pet> {
  const result = await ownerRequest(`pets/${id}/found`, token, { method: 'PATCH' })
  if (!result?.data || typeof result.data.id !== 'number') throw new Error('Сервер не вернул обновлённое объявление.')
  return result.data
}

export type PublicationStatus = 'published' | 'pending' | 'received'

const publicationFields = new Map([
  ['name', 'кличка'],
  ['species', 'вид животного'],
  ['street', 'место'],
  ['comment', 'описание'],
  ['contact_email', 'электронная почта'],
  ['contact_phone', 'телефон или Telegram'],
  ['latitude', 'точка на карте'],
  ['longitude', 'точка на карте'],
  ['photo', 'фотография'],
])

async function publicationError(response: Response): Promise<Error> {
  if (response.status === 401) {
    return new Error('Войдите в аккаунт в другой вкладке и повторите отправку.')
  }
  if (response.status === 413) {
    return new Error('Фотография слишком большая. Выберите файл до 5 МБ.')
  }
  if (response.status >= 500) {
    return new Error('Сервер временно недоступен. Попробуйте отправить объявление позже.')
  }

  const body = await response.json().catch(() => null)
  if (typeof body?.detail === 'string' && body.detail.trim()) {
    return new Error(`Объявление не принято. ${body.detail}`)
  }
  if (Array.isArray(body?.detail)) {
    const fields = new Set<string>()
    for (const issue of body.detail) {
      const field = Array.isArray(issue?.loc) ? publicationFields.get(issue.loc.at(-1)) : undefined
      if (field) fields.add(field)
    }
    if (fields.size > 0) {
      return new Error(`Проверьте поля и повторите отправку: ${Array.from(fields).join(', ')}.`)
    }
  }
  return new Error('Сервер не принял объявление. Проверьте данные и попробуйте ещё раз.')
}

export async function createPet(pet: NewPet, token: string): Promise<PublicationStatus> {
  const { photo, name, ...fields } = pet
  const body = new FormData()
  for (const [field, value] of Object.entries(fields)) {
    if (value !== undefined && value !== '') body.set(field, String(value))
  }
  if (name) body.set('name', name)
  if (photo) body.set('photo', photo)

  const response = await fetchApi(`${API_URL}/api/pets`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
    body,
  })

  if (!response.ok) {
    throw await publicationError(response)
  }

  const result = await response.json().catch(() => null)
  const status = result?.data?.moderation_status
  if (status === 'approved') return 'published'
  if (status === 'pending') return 'pending'
  if (status === 'rejected') {
    const reason = result.data.moderation_reason
    if (typeof reason === 'string' && reason.trim()) {
      throw new Error(`Объявление отклонено. ${reason}`)
    }
    throw new Error('Объявление отклонено модерацией. Проверьте текст и фотографию.')
  }
  return 'received'
}
