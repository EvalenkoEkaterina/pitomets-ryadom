import { useEffect, useState } from 'react'
import { AUTH_TOKEN_KEY, getCurrentUser } from '../api/auth'
import type { User } from '../api/auth'

export function useAuth() {
  const [user, setUser] = useState<User | null>(null)
  const [checkingSession, setCheckingSession] = useState(() => Boolean(localStorage.getItem(AUTH_TOKEN_KEY)))
  const [sessionError, setSessionError] = useState('')
  const [sessionCheck, setSessionCheck] = useState(0)

  useEffect(() => {
    const token = localStorage.getItem(AUTH_TOKEN_KEY)
    if (!token) return

    const controller = new AbortController()
    getCurrentUser(token, controller.signal)
      .then((currentUser) => {
        if (controller.signal.aborted) return
        if (!currentUser) localStorage.removeItem(AUTH_TOKEN_KEY)
        setUser(currentUser)
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setSessionError(error instanceof Error ? error.message : 'Не удалось проверить вход.')
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setCheckingSession(false)
      })

    return () => controller.abort()
  }, [sessionCheck])

  function onRetry() {
    setSessionError('')
    setCheckingSession(true)
    setSessionCheck((previous) => previous + 1)
  }

  function onSignIn(token: string, currentUser: User) {
    localStorage.setItem(AUTH_TOKEN_KEY, token)
    setUser(currentUser)
  }

  function onSignOut() {
    localStorage.removeItem(AUTH_TOKEN_KEY)
    setUser(null)
    setSessionError('')
  }

  return { user, checkingSession, sessionError, onRetry, onSignIn, onSignOut }
}
