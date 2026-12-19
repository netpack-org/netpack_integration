import { useEffect, useState } from 'react'
import { Check, Clock, Loader2, Mail, MapPin, MessageCircle, Phone } from 'lucide-react'
import { toast } from 'sonner'
import { SERVER_URL } from '@/constants/endpoint'
import { LANDING_CONFIG } from '../config'
import { HELP_TOPICS } from '../content'

const WHATSAPP_URL = `https://wa.me/${LANDING_CONFIG.whatsapp.phone}?text=${encodeURIComponent(
  LANDING_CONFIG.whatsapp.defaultMessage
)}`

const EMPTY_FORM = { fullName: '', email: '', phone: '', serviceInterest: HELP_TOPICS[0], message: '' }

const inputClass =
  'h-[46px] w-full rounded-lg border border-slate-300 bg-white px-3 font-normal text-slate-900 focus:border-[#0066CC] focus:outline-none'

export function ContactSection({ topic }: { topic?: string }) {
  const [info, setInfo] = useState({
    phone: LANDING_CONFIG.contact.phone,
    email: LANDING_CONFIG.contact.email,
    address: LANDING_CONFIG.contact.address,
    mapUrl: 'https://maps.google.com/maps?q=27.6975,85.3090&hl=en&z=16&output=embed',
  })
  const [form, setForm] = useState(EMPTY_FORM)
  const [sending, setSending] = useState(false)
  const [sentTo, setSentTo] = useState('')

  useEffect(() => {
    fetch(`${SERVER_URL}/api/website-content`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!d) return
        const coords = (d.mapCoordinates || '27.6975,85.3090').replace(/\s+/g, '')
        setInfo((cur) => ({
          phone: d.contactPhone || cur.phone,
          email: d.contactEmail || cur.email,
          address: d.contactAddress || cur.address,
          mapUrl: d.googleMapsUrl || `https://maps.google.com/maps?q=${encodeURIComponent(coords)}&hl=en&z=16&output=embed`,
        }))
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    if (topic) setForm((f) => ({ ...f, serviceInterest: topic }))
  }, [topic])

  const set = (k: keyof typeof EMPTY_FORM) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }))

  const send = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!form.fullName.trim() || !form.email.trim() || !form.message.trim()) {
      toast.error('Please fill in your name, email and message.')
      return
    }
    setSending(true)
    try {
      const digits = form.phone.trim().replace(/^0+/, '')
      const res = await fetch(`${SERVER_URL}/api/website-content/contact-message`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          fullName: form.fullName.trim(),
          email: form.email.trim(),
          phone: digits ? (digits.startsWith('+') ? digits : `+977-${digits}`) : '',
          serviceInterest: form.serviceInterest,
          message: form.message.trim(),
        }),
      })
      if (!res.ok) throw new Error(String(res.status))
      setSentTo(form.fullName.trim().split(' ')[0])
      setForm(EMPTY_FORM)
    } catch {
      toast.error(`Sorry, the message could not be sent. Please email ${info.email} or chat with us on WhatsApp.`)
    } finally {
      setSending(false)
    }
  }

  const details = [
    { label: 'Phone', value: info.phone, href: `tel:${info.phone.replace(/[^\d+]/g, '')}`, icon: Phone },
    { label: 'Email', value: info.email, href: `mailto:${info.email}`, icon: Mail },
    { label: 'Office', value: info.address, icon: MapPin },
    { label: 'Open', value: LANDING_CONFIG.contact.operatingHours, icon: Clock },
  ]

  return (
    <section id='contact' className='scroll-mt-20 border-t border-slate-200 bg-slate-50'>
      <div className='mx-auto flex max-w-6xl flex-wrap gap-10 px-4 py-16 sm:px-6 md:py-20'>
        <div className='flex min-w-0 flex-[1_1_420px] flex-col gap-5'>
          <h2 className='font-manrope text-3xl font-extrabold tracking-tight text-[#0D1B2A] md:text-4xl'>Talk to us</h2>
          <p className='text-[17px] leading-relaxed text-slate-600'>
            Questions about prices, customs or delivery times? Send us a message, or chat with us on WhatsApp.
          </p>
          <a
            href={WHATSAPP_URL}
            target='_blank'
            rel='noopener noreferrer'
            className='flex items-center gap-2.5 self-start rounded-xl bg-[#075E54] px-5 py-3.5 text-[17px] font-semibold text-white transition hover:bg-[#064C44]'
          >
            <MessageCircle className='h-5 w-5' />
            Chat on WhatsApp
          </a>
          <div className='grid gap-4 text-slate-700 sm:grid-cols-2'>
            {details.map(({ label, value, href, icon: Icon }) => (
              <div key={label} className='flex items-start gap-2.5'>
                <Icon className='mt-0.5 h-5 w-5 shrink-0 text-[#FF7A1A]' />
                <div className='flex min-w-0 flex-col gap-0.5'>
                  <span className='text-[13px] text-slate-500'>{label}</span>
                  {href ? (
                    <a href={href} className='font-medium break-words text-slate-800 hover:text-[#0066CC]'>
                      {value}
                    </a>
                  ) : (
                    <span className='font-medium break-words'>{value}</span>
                  )}
                </div>
              </div>
            ))}
          </div>
          <iframe
            title='NetPack Logistic office on Google Maps'
            src={info.mapUrl}
            loading='lazy'
            referrerPolicy='no-referrer-when-downgrade'
            className='h-60 w-full rounded-2xl border border-slate-200 bg-slate-200'
          />
        </div>

        <div
          id='message'
          className='min-w-0 flex-[1_1_420px] scroll-mt-24 rounded-[20px] border border-slate-200 bg-white p-5 shadow-sm sm:p-7'
        >
          {sentTo ? (
            <div className='flex flex-col items-start gap-3 py-6'>
              <span className='flex h-13 w-13 items-center justify-center rounded-full bg-[#E6F0FA]'>
                <Check className='h-6 w-6 text-[#0066CC]' />
              </span>
              <h3 className='font-manrope text-2xl font-extrabold text-[#0D1B2A]'>Message sent</h3>
              <p className='leading-relaxed text-slate-600'>
                Thanks, {sentTo}. Our team in Teku will get back to you soon.
              </p>
              <button
                type='button'
                onClick={() => setSentTo('')}
                className='h-11 rounded-lg border border-slate-300 px-4 font-semibold text-slate-700 hover:bg-slate-50'
              >
                Send another message
              </button>
            </div>
          ) : (
            <form onSubmit={send} aria-label='Send us a message' className='flex flex-col gap-4'>
              <div className='flex flex-col gap-1'>
                <h3 className='font-manrope text-2xl font-extrabold text-[#0D1B2A]'>Send us a message</h3>
                <span className='text-[15px] text-slate-600'>For pickups, prices or anything else.</span>
              </div>
              <div className='grid gap-3.5 sm:grid-cols-2'>
                <label className='flex flex-col gap-1.5 text-sm font-semibold text-slate-700'>
                  Full name
                  <input value={form.fullName} onChange={set('fullName')} placeholder='Your full name' autoComplete='name' className={inputClass} />
                </label>
                <label className='flex flex-col gap-1.5 text-sm font-semibold text-slate-700'>
                  Email
                  <input type='email' value={form.email} onChange={set('email')} placeholder='you@example.com' autoComplete='email' className={inputClass} />
                </label>
                <label className='flex flex-col gap-1.5 text-sm font-semibold text-slate-700'>
                  Phone
                  <span className='flex h-[46px] overflow-hidden rounded-lg border border-slate-300 focus-within:border-[#0066CC]'>
                    <span className='flex items-center border-r border-slate-300 bg-slate-100 px-2.5 font-medium text-slate-700'>+977</span>
                    <input type='tel' value={form.phone} onChange={set('phone')} placeholder='98XXXXXXXX' autoComplete='tel-national' className='min-w-0 flex-1 px-3 font-normal text-slate-900 focus:outline-none' />
                  </span>
                </label>
                <label className='flex flex-col gap-1.5 text-sm font-semibold text-slate-700'>
                  I need help with
                  <select value={form.serviceInterest} onChange={set('serviceInterest')} className={inputClass}>
                    {HELP_TOPICS.map((t) => (
                      <option key={t}>{t}</option>
                    ))}
                  </select>
                </label>
              </div>
              <label className='flex flex-col gap-1.5 text-sm font-semibold text-slate-700'>
                Message
                <textarea
                  rows={4}
                  value={form.message}
                  onChange={set('message')}
                  placeholder='What are you sending, and where to?'
                  className='resize-y rounded-lg border border-slate-300 px-3 py-2.5 font-normal text-slate-900 focus:border-[#0066CC] focus:outline-none'
                />
              </label>
              <button
                type='submit'
                disabled={sending}
                className='flex h-[50px] items-center justify-center gap-2 rounded-lg bg-[#0066CC] text-base font-semibold text-white transition hover:bg-[#0052A3] disabled:opacity-70'
              >
                {sending && <Loader2 className='h-4 w-4 animate-spin' />}
                {sending ? 'Sending…' : 'Send message'}
              </button>
            </form>
          )}
        </div>
      </div>
    </section>
  )
}
