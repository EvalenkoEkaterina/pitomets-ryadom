import { useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { finishPet, getMyPets, getPet } from '../api/pets'
import { AUTH_TOKEN_KEY } from '../api/auth'
import PetForm from '../components/PetForm'
import ModerationStatus from '../components/ModerationStatus'
import type { Pet } from '../types/pet'

function PetContent({ owner }: { owner: boolean }) {
  const { id } = useParams()
  const [searchParams] = useSearchParams()

  const [pet, setPet] = useState<Pet | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [failedPhoto, setFailedPhoto] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [finishing, setFinishing] = useState(false)
  const [confirmFinish, setConfirmFinish] = useState(false)
  const [actionError, setActionError] = useState('')
  const [actionMessage, setActionMessage] = useState('')
  const finishRequest = useRef(false)

  const query = searchParams.toString()
  const catalogUrl = owner ? '/my-pets' : query ? `/pets?${query}` : '/pets'
  const backLabel = owner ? '← Мои объявления' : '← В каталог'

  useEffect(() => {
    let ignore = false

    if (!id) {
      return
    }

    const controller = new AbortController()
    const request = owner
      ? getMyPets(localStorage.getItem(AUTH_TOKEN_KEY) || '', controller.signal).then(items => items.find(item => String(item.id) === id) || null)
      : getPet(id)
    request
      .then((data) => {
        if (!ignore) {
          setPet(data)
        }
      })
      .catch((error: unknown) => {
        if (!ignore) {
          setError(error instanceof Error ? error.message : 'Не удалось загрузить объявление. Попробуйте ещё раз.')
        }
      })
      .finally(() => {
        if (!ignore) {
          setIsLoading(false)
        }
      })

    return () => {
      ignore = true
      controller.abort()
    }
  }, [id, attempt, owner])

  function retry() {
    setError(null)
    setIsLoading(true)
    setAttempt(attempt + 1)
  }

  async function finish() {
    if (!owner || !pet || pet.status !== 'active' || finishRequest.current) return
    const token = localStorage.getItem(AUTH_TOKEN_KEY)
    if (!token) {
      setActionError('Войдите в аккаунт и повторите действие.')
      return
    }
    finishRequest.current = true
    setFinishing(true)
    setActionError('')
    setActionMessage('')
    try {
      setPet(await finishPet(pet.id, token))
      setConfirmFinish(false)
      setActionMessage('Поиск завершён.')
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'Не удалось завершить поиск.')
    } finally {
      finishRequest.current = false
      setFinishing(false)
    }
  }

  if (isLoading) {
    return (
      <main className="catalog-page">
        <Link className="catalog-link" to={catalogUrl}>
          {backLabel}
        </Link>
        <p role="status">Загружаем объявление...</p>
      </main>
    )
  }

  if (error) {
    return (
      <main className="catalog-page">
        <Link className="catalog-link" to={catalogUrl}>
          {backLabel}
        </Link>
        <p role="alert">{error}</p>
        <button onClick={retry}>Попробовать снова</button>
      </main>
    )
  }

  if (!pet) {
    return (
      <main className="catalog-page">
        <Link className="catalog-link" to={catalogUrl}>
          {backLabel}
        </Link>
        <h1>Объявление не найдено или удалено</h1>
      </main>
    )
  }

  let speciesLabel = 'Другой вид животного'

  if (pet.species === 'cat') {
    speciesLabel = 'Кошка'
  } else if (pet.species === 'dog') {
    speciesLabel = 'Собака'
  }

  let reportLabel = 'Не указан'

  if (pet.report_type === 'lost') {
    reportLabel = 'Потерян питомец'
  } else if (pet.report_type === 'found') {
    reportLabel = 'Найден питомец'
  }

  let statusLabel = 'Неизвестен'

  if (pet.status === 'active') {
    statusLabel = 'Поиск продолжается'
  } else if (pet.status === 'found') {
    statusLabel = 'Поиск завершён'
  }

  const name = pet.name || 'Кличка неизвестна'
  const email = pet.contact_email?.trim()
  const contact = pet.contact_phone?.trim() || ''
  const telegram = /^(?:@|https:\/\/t\.me\/)([a-z][a-z0-9_]{4,31})$/i.exec(contact)
  const phone = contact.replace(/[\s()-]/g, '')
  const phoneHref = /^\+?[1-9]\d{9,14}$/.test(phone) ? 'tel:' + phone : null

  return (
    <main className="catalog-page">
      <Link className="catalog-link" to={catalogUrl}>
        {backLabel}
      </Link>

      <h1>{name}</h1>

      <article className="pet-details">
        <div className="pet-details-image">
          {pet.photo_url && pet.photo_url !== failedPhoto ? (
            <img
              src={pet.photo_url}
              alt={name}
              onError={() => setFailedPhoto(pet.photo_url)}
            />
          ) : (
            <span>Фото недоступно</span>
          )}
        </div>

        <div className="pet-details-info">
          <p><strong>Тип объявления:</strong> {reportLabel}</p>
          <p><strong>Вид:</strong> {speciesLabel}</p>
          <p><strong>Место:</strong> {pet.street || 'Не указано'}</p>
          <p><strong>Статус поиска:</strong> {statusLabel}</p>
          {owner && <ModerationStatus pet={pet} />}

          <h2>Описание</h2>
          <p className="pet-description">
            {pet.comment || 'Описание не добавлено.'}
          </p>

          <h2>Связаться</h2>
          {email && (
            <p><a href={`mailto:${email}`}>{email}</a></p>
          )}
          {phoneHref && (
            <p><strong>Телефон:</strong> <a href={phoneHref}>{contact}</a></p>
          )}
          {telegram && (
            <p><strong>Telegram:</strong> <a href={`https://t.me/${telegram[1]}`}>@{telegram[1]}</a></p>
          )}
          {!email && !phoneHref && !telegram && <p>Контакт не указан.</p>}
        </div>
      </article>
      {owner && <section className="pet-form">
        {actionError && <p role="alert" className="form-error">{actionError}</p>}
        {actionMessage && <p role="status">{actionMessage}</p>}
        {editing ? <>
          <h2>Редактировать объявление</h2>
          <PetForm pet={pet} reportType={pet.report_type || 'lost'} onCancel={() => setEditing(false)} onSaved={updated => {
            setPet(updated)
            setEditing(false)
            setActionMessage('Изменения сохранены.')
          }} />
        </> : <>
          <button type="button" disabled={finishing} onClick={() => { setEditing(true); setConfirmFinish(false); setActionError(''); setActionMessage('') }}>Редактировать</button>
          {pet.status === 'active' && (confirmFinish ? <>
            <p>Завершить поиск по этому объявлению?</p>
            <button type="button" disabled={finishing} onClick={() => void finish()}>{finishing ? 'Завершаем…' : 'Подтвердить завершение'}</button>
            <button type="button" disabled={finishing} onClick={() => setConfirmFinish(false)}>Отмена</button>
          </> : <button type="button" onClick={() => { setConfirmFinish(true); setActionError(''); setActionMessage('') }}>Завершить поиск</button>)}
        </>}
      </section>}
    </main>
  )
}

export default function PetPage({ owner = false }: { owner?: boolean }) {
  const { id } = useParams()
  return <PetContent key={`${owner}-${id}`} owner={owner} />
}
