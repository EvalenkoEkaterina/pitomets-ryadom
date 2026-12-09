import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { getMyPets } from '../api/pets'
import { AUTH_TOKEN_KEY } from '../api/auth'
import PetCard from '../components/PetCard'
import type { Pet } from '../types/pet'

export default function MyPetsPage() {
  const [pets, setPets] = useState<Pet[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    getMyPets(localStorage.getItem(AUTH_TOKEN_KEY) || '', controller.signal)
      .then(items => { if (!controller.signal.aborted) setPets(items) })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setError(error instanceof Error ? error.message : 'Не удалось загрузить объявления.')
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [attempt])

  return <main className="catalog-page">
    <Link className="catalog-link" to="/login">← В аккаунт</Link>
    <h1>Мои объявления</h1>
    <div className="buttons">
      <Link className="button_1" to="/publish/lost">Сообщить о пропаже</Link>
      <Link className="button_2" to="/publish/found">Сообщить о находке</Link>
    </div>
    {loading && <p role="status">Загружаем объявления…</p>}
    {error && <div>
      <p role="alert" className="form-error">{error}</p>
      <button type="button" onClick={() => { setError(''); setLoading(true); setAttempt(value => value + 1) }}>Попробовать снова</button>
    </div>}
    {!loading && !error && (
      pets.length === 0 ? <p>У вас пока нет объявлений.</p> :
        <div className="pets-list">{pets.map(pet => <PetCard key={pet.id} pet={pet} owner />)}</div>
    )}
  </main>
}
