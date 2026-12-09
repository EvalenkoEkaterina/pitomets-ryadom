import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import type { useAuth } from '../auth/useAuth'

export default function AccountRequired({ auth, children }: { auth: ReturnType<typeof useAuth>; children: ReactNode }) {
  if (auth.checkingSession) return <main className="catalog-page"><p role="status">Проверяем вход…</p></main>
  if (auth.sessionError) return <main className="catalog-page">
    <p role="alert">{auth.sessionError}</p>
    <button type="button" onClick={auth.onRetry}>Повторить проверку</button>
    <Link className="catalog-link" to="/login">В аккаунт</Link>
  </main>
  if (!auth.user) return <main className="catalog-page">
    <h1>Мои объявления</h1>
    <p>Войдите в аккаунт, чтобы посмотреть свои объявления.</p>
    <Link className="button_1" to="/login">Войти</Link>
  </main>
  return <div key={auth.user.id}>{children}</div>
}
