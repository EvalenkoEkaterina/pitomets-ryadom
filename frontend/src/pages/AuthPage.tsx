import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, Navigate } from 'react-router-dom'
import { authenticate } from '../api/auth'
import type { User } from '../api/auth'

type AuthPageProps = {
  mode: 'login' | 'register'
  user: User | null
  checkingSession: boolean
  sessionError: string
  onRetry: () => void
  onSignIn: (token: string, user: User) => void
  onSignOut: () => void
}

export default function AuthPage({
  mode, user, checkingSession, sessionError, onRetry, onSignIn, onSignOut,
}: AuthPageProps) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [repeat, setRepeat] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const request = useRef<AbortController | null>(null)
  const isRegister = mode === 'register'

  useEffect(() => () => request.current?.abort(), [])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (request.current) return

    const address = email.trim()
    const emailField = event.currentTarget.elements.namedItem('email')
    if (address.length < 4 || address.length > 100 || !(emailField instanceof HTMLInputElement) || emailField.validity.typeMismatch) {
      setError('Введите правильный адрес электронной почты.')
      return
    }
    if (!password.trim() || password.length < 4 || password.length > 100) {
      setError('Укажите пароль длиной от 4 до 100 символов.')
      return
    }
    if (isRegister && repeat !== password) {
      setError('Пароли не совпадают.')
      return
    }

    const controller = new AbortController()
    request.current = controller
    setError('')
    setSubmitting(true)
    try {
      const session = await authenticate(mode, address, password, controller.signal)
      if (controller.signal.aborted) return
      onSignIn(session.token, session.user)
      setEmail('')
      setPassword('')
      setRepeat('')
    } catch (error) {
      if (!controller.signal.aborted) {
        setError(error instanceof Error ? error.message : 'Не удалось выполнить запрос.')
      }
    } finally {
      request.current = null
      if (!controller.signal.aborted) setSubmitting(false)
    }
  }

  if (user && isRegister) return <Navigate to="/login" replace />

  let title = isRegister ? 'Регистрация' : 'Вход'
  if (user) title = 'Аккаунт'

  return (
    <main className="catalog-page">
      <Link className="catalog-link" to="/">← На главную</Link>
      <h1>{title}</h1>
      {checkingSession && <p role="status">Проверяем вход…</p>}
      {sessionError && (
        <div className="pet-form">
          <p className="form-error" role="alert">{sessionError}</p>
          <button type="button" onClick={onRetry}>Повторить проверку</button>
          <button type="button" onClick={onSignOut}>Выйти на этом устройстве</button>
        </div>
      )}
      {user && (
        <div className="pet-form">
          <p style={{ overflowWrap: 'anywhere' }}>Вы вошли как <strong>{user.email}</strong></p>
          <Link className="button_1" to="/my-pets">Мои объявления</Link>
          <button type="button" onClick={onSignOut}>Выйти</button>
        </div>
      )}
      {!checkingSession && !sessionError && !user && (
        <form className="pet-form" noValidate onSubmit={submit}>
          <fieldset disabled={submitting}>
            <label>
              Электронная почта
              <input name="email" type="email" required autoComplete="username" minLength={4} maxLength={100}
                value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@example.com" />
            </label>
            <label>
              Пароль
              <input required type="password" minLength={4} maxLength={100}
                autoComplete={isRegister ? 'new-password' : 'current-password'}
                value={password} onChange={(event) => setPassword(event.target.value)} />
            </label>
            {isRegister && (
              <label>
                Повторите пароль
                <input required type="password" maxLength={100} autoComplete="new-password"
                  value={repeat} onChange={(event) => setRepeat(event.target.value)} />
              </label>
            )}
            {error && <p className="form-error" role="alert">{error}</p>}
            <button type="submit">{submitting ? 'Отправляем…' : isRegister ? 'Зарегистрироваться' : 'Войти'}</button>
          </fieldset>
          <Link className="catalog-link" to={isRegister ? '/login' : '/register'}>
            {isRegister ? 'Уже есть аккаунт? Войти' : 'Нет аккаунта? Зарегистрироваться'}
          </Link>
        </form>
      )}
    </main>
  )
}
