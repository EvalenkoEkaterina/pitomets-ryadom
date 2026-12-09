import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { AUTH_TOKEN_KEY } from '../api/auth'
import { createPet, updatePet } from '../api/pets'
import type { PetUpdate, PublicationStatus } from '../api/pets'
import type { Pet } from '../types/pet'
import LocationPicker from './LocationPicker'
import type { MapPoint } from './LocationPicker'

type Props = { reportType: 'lost' | 'found' } & ({ pet?: undefined; onSaved?: never; onCancel?: never } | { pet: Pet; onSaved: (pet: Pet) => void; onCancel: () => void })

const limits = { name: 100, street: 100, comment: 2000, contact: 100 }

export default function PetForm({ reportType, pet, onSaved, onCancel }: Props) {
  const [species, setSpecies] = useState(pet?.species || 'cat')
  const [name, setName] = useState(pet?.name || '')
  const [breed, setBreed] = useState(pet?.breed || '')
  const [street, setStreet] = useState(pet?.street || '')
  const [comment, setComment] = useState(pet?.comment || '')
  const [contactType, setContactType] = useState(/^(?:@|https:\/\/t\.me\/)/i.test(pet?.contact_phone || '') ? 'telegram' : 'phone')
  const [phoneOrTelegram, setPhoneOrTelegram] = useState(pet?.contact_phone || '')
  const [email, setEmail] = useState(pet?.contact_email || '')
  const [point, setPoint] = useState<MapPoint | null>(
    pet?.latitude != null && pet.longitude != null ? { latitude: pet.latitude, longitude: pet.longitude } : null,
  )
  const [photoPreview, setPhotoPreview] = useState('')
  const [photo, setPhoto] = useState<File | null>(null)
  const [photoError, setPhotoError] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [submitted, setSubmitted] = useState<PublicationStatus | null>(null)
  const isSending = useRef(false)

  useEffect(() => () => { if (photoPreview) URL.revokeObjectURL(photoPreview) }, [photoPreview])

  async function submit(form: HTMLFormElement) {
    if (isSending.current || submitted) return
    setError('')
    if (street.trim().length < 2 || !comment.trim()) {
      setError('Укажите место (от 2 символов) и описание.')
      return
    }
    const contact = phoneOrTelegram.trim()
    const address = email.trim()
    if (!pet && !contact && !address) {
      setError('Укажите хотя бы один контакт: почту, телефон или Telegram.')
      return
    }
    if (pet && ((!contact && pet.contact_phone?.trim()) || (!address && pet.contact_email?.trim()))) {
      setError('Сервер пока не позволяет удалить уже сохранённый контакт. Можно заменить его другим.')
      return
    }
    if (breed.length > limits.name || name.length > limits.name || street.length > limits.street || comment.length > limits.comment ||
        contact.length > limits.contact || address.length > limits.contact) {
      setError('Превышена допустимая длина одного из полей.')
      return
    }
    const emailInput = form.elements.namedItem('contact_email')
    if (address && address !== pet?.contact_email?.trim() && emailInput instanceof HTMLInputElement && emailInput.validity.typeMismatch) {
      setError('Введите действительный адрес электронной почты.')
      return
    }
    let contactPhone = contact
    if (contact && contact !== pet?.contact_phone?.trim() && contactType === 'phone') {
      contactPhone = contact.replace(/[\s()-]/g, '')
      if (!/^\+?[1-9]\d{9,14}$/.test(contactPhone)) {
        setError('Введите телефон: от 10 до 15 цифр, например +7 999 123-45-67.')
        return
      }
    }
    if (contact && contact !== pet?.contact_phone?.trim() && contactType === 'telegram') {
      const username = contact.replace(/^https:\/\/t\.me\//i, '').replace(/^@/, '')
      if (!/^[a-zA-Z][a-zA-Z0-9_]{4,31}$/.test(username)) {
        setError('Укажите Telegram: @username или https://t.me/username. От 5 до 32 латинских букв, цифр или подчёркиваний, начало — буква.')
        return
      }
      contactPhone = '@' + username
    }
    const token = localStorage.getItem(AUTH_TOKEN_KEY)
    if (!token) {
      setError('Войдите в аккаунт в другой вкладке и повторите отправку.')
      return
    }

    isSending.current = true
    setSubmitting(true)
    try {
      if (pet) {
        const data: PetUpdate = {}
        if (name.trim() !== (pet.name || '').trim()) data.name = name.trim()
        if (breed.trim() !== (pet.breed || '').trim()) data.breed = breed.trim()
        if (species !== pet.species) data.species = species
        if (street.trim() !== pet.street.trim()) data.street = street.trim()
        if (comment.trim() !== (pet.comment || '').trim()) data.comment = comment.trim()
        if (address !== (pet.contact_email || '').trim()) data.contact_email = address
        if (contactPhone !== (pet.contact_phone || '').trim()) data.contact_phone = contactPhone
        if (point && (point.latitude !== pet.latitude || point.longitude !== pet.longitude)) {
          data.latitude = point.latitude
          data.longitude = point.longitude
        }
        if (Object.keys(data).length === 0) {
          onSaved(pet)
          return
        }
        onSaved(await updatePet(pet.id, data, token))
        return
      }
      const status = await createPet({
        name: name.trim(),
        species,
        street: street.trim(),
        report_type: reportType,
        comment: comment.trim(),
        contact_email: address,
        contact_phone: contactPhone,
        latitude: point?.latitude,
        longitude: point?.longitude,
        photo,
      }, token)
      setSubmitted(status)
    } catch (error) {
      setError(error instanceof Error ? error.message : pet ? 'Не удалось сохранить изменения.' : 'Не удалось отправить объявление. Попробуйте ещё раз.')
    } finally {
      isSending.current = false
      setSubmitting(false)
    }
  }

  if (submitted) {
    const messages = {
      published: 'Объявление опубликовано.',
      pending: 'Объявление отправлено на модерацию.',
      received: 'Объявление принято сервером. Статус публикации пока неизвестен.',
    }
    return <div><p role="status">{messages[submitted]}</p><Link className="catalog-link" to="/my-pets">Мои объявления</Link></div>
  }

  return <form className="pet-form" noValidate onSubmit={(event) => { event.preventDefault(); void submit(event.currentTarget) }}>
    {!pet && <p>Для отправки объявления нужно <Link className="catalog-link" to="/login" target="_blank" rel="noopener">войти в аккаунт</Link>.</p>}
    <fieldset disabled={submitting}>
      <label>Вид животного<select value={species} onChange={(event) => setSpecies(event.target.value)}><option value="cat">Кошка</option><option value="dog">Собака</option>{pet && pet.species !== 'cat' && pet.species !== 'dog' && <option value={pet.species}>{pet.species}</option>}</select></label>
      <label>Кличка — необязательно<input value={name} maxLength={limits.name} onChange={(event) => setName(event.target.value)} placeholder="Если известна"/><small>До {limits.name} символов</small></label>
      {pet && <label>Порода<input value={breed} maxLength={limits.name} onChange={event => setBreed(event.target.value)} /></label>}
      <label>Описание — обязательно<textarea required value={comment} maxLength={limits.comment} rows={5} onChange={(event) => setComment(event.target.value)} placeholder="Приметы животного и обстоятельства"/><small>{comment.length} / {limits.comment}</small></label>
      <label>Место — обязательно<input required value={street} maxLength={limits.street} onChange={(event) => setStreet(event.target.value)} placeholder="Улица, дом или ориентир"/><small>До {limits.street} символов</small></label>
      <section className="form-location"><h2>{reportType === 'lost' ? 'Где пропал питомец?' : 'Где найден питомец?'}</h2><p>Выберите именно место события. Ваше текущее местоположение может отличаться.</p><LocationPicker value={point} onChange={(value) => { if (!isSending.current) setPoint(value) }} disabled={submitting}/></section>
      <p>Укажите хотя бы один контакт: почту, телефон или Telegram.</p>
      <label>Электронная почта<input name="contact_email" type="email" maxLength={limits.contact} value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@example.com"/></label>
      <label>Дополнительный способ связи<select value={contactType} onChange={(event) => { setContactType(event.target.value); setPhoneOrTelegram(''); setError('') }}><option value="phone">Телефон</option><option value="telegram">Telegram</option></select></label>
      <label>{contactType === 'phone' ? 'Телефон' : 'Telegram'}<input type={contactType === 'phone' ? 'tel' : 'text'} maxLength={limits.contact} value={phoneOrTelegram} onChange={(event) => setPhoneOrTelegram(event.target.value)} placeholder={contactType === 'phone' ? '+7 999 123-45-67' : '@username'}/></label>
      {!pet && <>
      <label className="photo-picker"><span>Фотография — необязательно</span><span className="photo-picker-button">Выбрать фотографию</span><input className="photo-input" type="file" accept="image/jpeg,image/png,image/webp" onChange={(event) => {
        const file = event.target.files?.[0]
        setPhotoError('')
        if (!file) return
        if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || file.size > 5 * 1024 * 1024) {
          setPhotoError('Выберите JPEG, PNG или WebP до 5 МБ. Предыдущее фото, если было, сохранено.')
          event.target.value = ''
          return
        }
        setPhotoPreview(URL.createObjectURL(file))
        setPhoto(file)
        event.target.value = ''
      }}/><span className="photo-picker-status">{photo?.name || 'Фотография не выбрана'}</span></label>
      {photoError && <p className="form-error" role="alert">{photoError}</p>}
      {photoPreview && <><img className="photo-preview" src={photoPreview} alt="Предпросмотр выбранной фотографии"/><button type="button" className="button_2" onClick={() => { setPhotoPreview(''); setPhoto(null) }}>Убрать фотографию</button></>}
      </>}
      {pet && <p>Фотографию и тип объявления пока нельзя изменить через API.</p>}
      <button type="submit">{submitting ? 'Отправляем…' : pet ? 'Сохранить изменения' : 'Отправить объявление'}</button>
      {pet && <button type="button" className="button_2" onClick={onCancel}>Отмена</button>}
    </fieldset>
    {error && <p className="form-error" role="alert">{error}</p>}
  </form>
}
