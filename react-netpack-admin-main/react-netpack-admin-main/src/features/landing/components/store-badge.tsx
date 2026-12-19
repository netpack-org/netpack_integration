/** App Store / Google Play button used in the hero and the footer. */
export function StoreBadge({
  href,
  small,
  big,
  icon,
  compact = false,
}: {
  href: string
  small: string
  big: string
  icon: React.ReactNode
  /** Smaller, outlined version for the dark footer */
  compact?: boolean
}) {
  return (
    <a
      href={href}
      target='_blank'
      rel='noopener noreferrer'
      className={
        compact
          ? 'flex min-h-11 items-center gap-2 rounded-lg border border-white/25 px-3 py-1.5 text-white hover:border-white/50 hover:bg-white/5'
          : 'flex min-h-11 items-center gap-2.5 rounded-xl bg-slate-900 px-4.5 py-2.5 text-white hover:bg-slate-800'
      }
    >
      {icon}
      <span className='flex flex-col leading-tight'>
        <span className={compact ? 'text-[10px] text-slate-300' : 'text-[11px] text-slate-300'}>{small}</span>
        <span className={compact ? 'text-[14px] font-semibold' : 'text-[17px] font-semibold'}>{big}</span>
      </span>
    </a>
  )
}
