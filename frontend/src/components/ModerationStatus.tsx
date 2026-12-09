import type { Pet } from '../types/pet'

export default function ModerationStatus({ pet }: { pet: Pet }) {
  const labels = {
    approved: 'Одобрено',
    pending: 'На модерации',
    rejected: 'Отклонено',
  }
  const status = pet.moderation_status
  return <>
    <p><strong>Модерация:</strong> {status ? labels[status] || 'Статус неизвестен' : 'Статус неизвестен'}</p>
    {status === 'rejected' && pet.moderation_reason && <p>{pet.moderation_reason}</p>}
  </>
}
