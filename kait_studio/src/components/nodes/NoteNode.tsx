import { useCallback, useState, useEffect, type ChangeEvent } from 'react'
import { type NodeProps, type Node, NodeResizer } from '@xyflow/react'
import { StickyNote } from 'lucide-react'
import clsx from 'clsx'
import { NodeEntryMark, NodeOutputModeBadge } from './common/NodeMetaMarks'

const COLORS = {
    yellow: { bg: 'bg-[#fffae5]', border: 'border-[#fef08a]', accent: 'text-yellow-600', handle: 'bg-yellow-400' },
    blue: { bg: 'bg-[#eff6ff]', border: 'border-[#bfdbfe]', accent: 'text-blue-600', handle: 'bg-blue-400' },
    green: { bg: 'bg-[#f0fdf4]', border: 'border-[#bbf7d0]', accent: 'text-green-600', handle: 'bg-green-400' },
    pink: { bg: 'bg-[#fdf2f8]', border: 'border-[#fbcfe8]', accent: 'text-pink-600', handle: 'bg-pink-400' },
    purple: { bg: 'bg-[#faf5ff]', border: 'border-[#e9d5ff]', accent: 'text-purple-600', handle: 'bg-purple-400' },
} as const

type ColorType = keyof typeof COLORS

interface NoteNodeData extends Record<string, unknown> {
    label?: string
    text?: string
    content?: string
    color?: string
    isEntry?: boolean
    isTerminal?: boolean
}

type NoteNodeType = Node<NoteNodeData>

/**
 * NoteNode - 시각적 메모/주석용 노드
 * 
 * 기능:
 * - 텍스트 자유 Input (textarea)
 * - 크기 조절 (Resizable)
 * - 색상 변경 (Color Palette)
 */
export function NoteNode({ data, selected }: NodeProps<NoteNodeType>) {
    const [text, setText] = useState((data.label as string) || (data.text as string) || '')
    const [color, setColor] = useState<ColorType>((data.color as ColorType) || 'yellow')
    const isEntry = !!data.isEntry
    const isTerminal = typeof data.isTerminal === 'boolean' ? data.isTerminal : undefined

    // 리렌더링 시 데이터 동기화
    useEffect(() => {
        setText(data.label || data.text || '')
        if (data.color) setColor(data.color as ColorType)
    }, [data.label, data.text, data.color])

    const handleChange = useCallback((evt: ChangeEvent<HTMLTextAreaElement>) => {
        const newVal = evt.target.value
        setText(newVal)
        data.label = newVal
        data.text = newVal
        data.content = newVal
    }, [data])

    const handleColorChange = useCallback((newColor: ColorType) => {
        setColor(newColor)
        data.color = newColor

        // 데이터 업데이트 이벤트를 강제로 발생시키기 위해 필요하다면...
        // 현재 구조상 data 객체가 참조로 전달되므로 직접 Edit하고
        // ReactFlow 내부 업데이트 주기를 기다립니다. 
        // 만약 즉시 반영이 필요하면 useStore의 updateNode를 호출해야 합니다.
    }, [data])

    const currentStyle = COLORS[color] || COLORS.yellow

    return (
        <div
            className={clsx(
                "group relative flex flex-col w-full h-full rounded-xl transition-all duration-200",
                currentStyle.bg,
                currentStyle.border,
                selected ? 'border-2 ring-1 ring-black/5' : 'border'
            )}
            style={{
                minWidth: 200,
                minHeight: 160
            }}
        >
            <NodeEntryMark
                isEntry={isEntry}
                placement="inset-left"
                size="compact"
                className="!border !border-yellow-300/80 !bg-white/90 !text-yellow-600"
            />

            <NodeResizer
                minWidth={200}
                minHeight={160}
                isVisible={selected}
                lineClassName="border-blue-400"
                handleClassName="h-3 w-3 bg-white border-2 border-blue-400 rounded"
            />

            {/* Handles 제거됨 - Note 노드는 실행 흐름과 무관한 순수 시각적 요소여야 함 */}

            {/* Header */}
            <div className="overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-sm flex items-center justify-between px-4 py-3 select-none">
                <div className={clsx("flex items-center gap-2", currentStyle.accent)}>
                    <StickyNote size={16} />
                    <span className="text-[11px] font-bold uppercase tracking-wider opacity-80">Note</span>
                </div>

                {/* Color Palette - 호버되거나 Select되었을 때 더 잘 보이게 */}
                <div className={clsx(
                    "overlay-rail overlay-rail--end items-center gap-1.5 transition-opacity duration-200",
                    selected ? "overlay-reveal--visible" : "overlay-reveal"
                )}>
                    {(Object.keys(COLORS) as ColorType[]).map((c) => (
                        <button
                            key={c}
                            onClick={(e) => {
                                e.stopPropagation();
                                handleColorChange(c);
                            }}
                            className={clsx(
                                "w-4 h-4 rounded-full border transition-transform hover:scale-110",
                                c === 'yellow' ? "bg-[#fef08a] border-yellow-300" :
                                    c === 'blue' ? "bg-[#bfdbfe] border-blue-300" :
                                        c === 'green' ? "bg-[#bbf7d0] border-green-300" :
                                            c === 'pink' ? "bg-[#fbcfe8] border-pink-300" :
                                                "bg-[#e9d5ff] border-purple-300",
                                color === c && "ring-1 ring-offset-1 ring-black/20 scale-110"
                            )}
                            title={`${c} theme`}
                        />
                    ))}
                </div>
            </div>

            {/* Content Area */}
            <div className="flex-1 px-4 pb-4 overflow-hidden flex flex-col">
                <textarea
                    className={clsx(
                        "nodrag flex-1 w-full h-full bg-transparent resize-none border-none focus:ring-0",
                        "text-slate-700 font-medium text-sm leading-relaxed",
                        "placeholder:text-slate-400 outline-none"
                    )}
                    value={text}
                    onChange={handleChange}
                    placeholder="Write something..."
                    onKeyDown={(e) => e.stopPropagation()}
                    spellCheck={false}
                />
            </div>

            <NodeOutputModeBadge
                isTerminal={isTerminal}
                showLabel={false}
                placement="inset-bottom-right"
                size="compact"
                className="!bg-white/90 !border !border-slate-200"
            />
        </div>
    )
}

export default NoteNode

