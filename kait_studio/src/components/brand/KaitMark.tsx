import { memo, type SVGProps } from 'react'
import clsx from 'clsx'

const KAIT_MARK_PATH = `M 585.1 381.3 L 601 381.8 L 711.7 431.2 L 681 449.5 L 596.9 507.5 L 590 516.1 L 590 523.4 L 593.7 529.6 L 699 600.6 L 708.8 601.4 L 743.1 585.9 L 751.3 585.9 L 760.7 592.8 L 763.1 600.2 L 761.5 661.4 L 754.9 682.7 L 740.2 706.3 L 714.5 730.4 L 677 751.7 L 654.9 759.8 L 629.6 766.4 L 584.7 772.1 L 553.6 771.3 L 549.2 765.1 L 549.2 738.2 L 546.7 732.5 L 538.9 727.2 L 484.2 727.2 L 479.3 729.6 L 474.8 735.7 L 474 766 L 470.8 770 L 467.9 772.1 L 439.3 772.1 L 402.6 768 L 361.7 757.4 L 333.2 745.1 L 303.8 726.4 L 279.7 701.4 L 269.1 683.5 L 264.2 670.4 L 260.9 654.9 L 260.9 592 L 263.3 586.3 L 273.6 577.7 L 435.2 506.7 L 458.5 505.5 L 458.5 644.3 L 464.2 659 L 472.8 666.7 L 481 670 L 542.2 670 L 552 665.9 L 559.8 658.2 L 564.7 645.9 L 564.7 403.4 L 572 388.7 Z M 453.6 229.5 L 467.1 229.1 L 473.2 233.5 L 474.8 262.9 L 479.3 269.1 L 484.2 271.5 L 538.9 271.5 L 543 269.9 L 549.2 261.3 L 549.2 236 L 556.1 229.1 L 596.9 231.5 L 642.7 239.7 L 678.6 251.1 L 705.5 264.2 L 722.7 275.6 L 738.6 289.9 L 750.9 306.2 L 757.4 319.3 L 763.1 347 L 763.1 401.8 L 760.7 409.1 L 752.1 416.1 L 743.9 416.9 L 738.2 415.2 L 529.1 324.6 L 518.5 322.1 L 507.1 322.1 L 485.9 328.7 L 282.5 416.1 L 274.4 416.9 L 267.8 414.4 L 260.9 405 L 261.7 334.8 L 268.2 314.4 L 274.8 303 L 294 281.3 L 322.6 261.7 L 341.3 252.7 L 369.1 242.9 L 408.3 234 Z M 425 381.3 L 437.7 380.9 L 442.6 382.6 L 448.3 385.8 L 456.9 396.9 L 458.5 401.8 L 458.5 476.9 L 442.6 478.1 L 426.3 483 L 284.2 546.7 L 274.4 548.3 L 267.8 545.9 L 260.9 536.5 L 260.9 460.6 L 265 452.4 L 273.6 446.3 Z M 743.5 451.6 L 749.6 451.2 L 757 454.4 L 761.5 459.7 L 763.1 465.5 L 763.1 538.9 L 760.7 546.3 L 756.2 551.6 L 717 569.6 L 708.8 571.2 L 703.1 569.6 L 690.8 561.4 L 639.8 524.2 L 639.8 518.5 L 659.8 502.6 L 710.4 469.1 Z`

export interface KaitMarkProps extends SVGProps<SVGSVGElement> {
  decorative?: boolean
}

function KaitMark({ className, decorative = false, ...props }: KaitMarkProps) {
  const accessibilityProps: SVGProps<SVGSVGElement> = decorative
    ? { 'aria-hidden': true }
    : { role: 'img', 'aria-label': 'KAIT Strata Aperture mark' }

  return (
    <svg
      viewBox="0 0 1024 1024"
      className={clsx('kait-mark', className)}
      xmlns="http://www.w3.org/2000/svg"
      focusable="false"
      shapeRendering="geometricPrecision"
      {...accessibilityProps}
      {...props}
    >
      <path d={KAIT_MARK_PATH} fill="currentColor" fillRule="evenodd" />
    </svg>
  )
}

export default memo(KaitMark)
