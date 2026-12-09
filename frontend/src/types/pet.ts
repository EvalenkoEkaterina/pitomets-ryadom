export type Pet = {
  id: number
  name: string | null
  species: string
  street: string
  report_type: 'lost' | 'found' | null
  comment: string | null
  contact_email: string | null
  contact_phone?: string | null
  photo_url: string | null
  status: 'active' | 'found'
  moderation_status?: 'pending' | 'approved' | 'rejected' | null
  moderation_reason?: string | null
  breed?: string | null
  latitude?: number | null
  longitude?: number | null
}