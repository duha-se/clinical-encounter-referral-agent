import artwork from '../../assets/consultation-reference.png'

/**
 * The supplied consultation drawing, unmodified. The wrapper crops away the screenshot's
 * bottom border and text (top 280 of 346 rows) and feathers the edges into the page.
 */
export function ConsultationArt({ className = '' }: { className?: string }) {
  return (
    <div
      aria-hidden="true"
      className={`aspect-[684/280] overflow-hidden [mask-composite:intersect] [mask-image:linear-gradient(to_right,transparent,black_3%,black_97%,transparent),linear-gradient(to_bottom,transparent,black_6%)] ${className}`}
    >
      <img src={artwork} alt="" width={684} height={346} className="block h-auto w-full" />
    </div>
  )
}
