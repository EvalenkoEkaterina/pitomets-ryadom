import { fetchApi } from './fetchApi'

const AUTH_API = `${(import.meta.env.VITE_API_URL || '').replace(/\/$/, '')}/api/auth`

export type User = {
  id: number
  email: string
}

export const AUTH_TOKEN_KEY = 'pitomets-ryadom.auth-token'

function readUser(body: unknown): User {
  if (typeof body === 'object' && body !== null &&
      'id' in body && typeof body.id === 'number' &&
      'email' in body && typeof body.email === 'string') {
    return { id: body.id, email: body.email }
  }
  throw new Error('Сервер вернул данные аккаунта в неизвестном формате.')
}

export async function getCurrentUser(token: string, signal?: AbortSignal): Promise<User | null> {
  const response = await fetchApi(`${AUTH_API}/me`, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  })
  if (response.status === 401) return null
  if (!response.ok) throw new Error('Не удалось проверить вход. Попробуйте ещё раз.')

  const body = await response.json().catch(() => null)
  return readUser(body?.user ?? body)
}

export async function authenticate(mode: 'login' | 'register', email: string, password: string, signal: AbortSignal) {
  const response = await fetchApi(`${AUTH_API}/${mode}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
    signal,
  })
  const body = await response.json().catch(() => null)

  if (!response.ok) {
    if (response.status === 401 && mode === 'login') throw new Error('Неверная почта или пароль.')
    if (response.status === 409 && mode === 'register') throw new Error('Аккаунт с такой почтой уже существует.')
    if (response.status === 422) throw new Error('Проверьте адрес почты и длину пароля.')
    if (response.status < 500 && typeof body?.detail === 'string' && body.detail.trim()) {
      throw new Error(body.detail)
    }
    throw new Error('Не удалось выполнить запрос. Попробуйте ещё раз.')
  }

  const token = body?.access_token ?? body?.token
  if (typeof token !== 'string' || !token.trim()) {
    throw new Error('Сервер не вернул токен входа.')
  }
  if (body.user) return { token, user: readUser(body.user) }

  const user = await getCurrentUser(token, signal)
  if (!user) throw new Error('Сервер не подтвердил вход. Попробуйте войти ещё раз.')
  return { token, user }
}
