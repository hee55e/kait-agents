import { Bot, GitMerge, Globe, Hand, Layers, Terminal, TextCursor, Flag, Wrench } from 'lucide-react'
import type { ElementType } from 'react'

export interface NodeTypeMenuItem {
    type: string
    nodeType: string
    label: string
    icon: ElementType
    colorVar: string
    description: string
}

export interface NodeTypeMenuCategory {
    category: string
    items: NodeTypeMenuItem[]
}

export const NODE_TYPE_MENU: NodeTypeMenuCategory[] = [
    {
        category: 'Visual & Utility',
        items: [
            { type: 'note', nodeType: 'note_node', label: 'Memo', icon: TextCursor, colorVar: 'var(--color-royal-gold)', description: 'Write notes and comments' },
        ],
    },
    {
        category: 'Core Nodes',
        items: [
            { type: 'llm', nodeType: 'llm_node', label: 'LLM', icon: Bot, colorVar: 'var(--node-llm)', description: 'Call AI models' },
            { type: 'tool', nodeType: 'tool_node', label: 'Tool', icon: Wrench, colorVar: 'var(--node-tool)', description: 'Run UTCP tools' },
        ],
    },
    {
        category: 'Logic Nodes',
        items: [
            { type: 'input', nodeType: 'input_node', label: 'Input', icon: TextCursor, colorVar: 'var(--color-cyan)', description: 'User input' },
            { type: 'output', nodeType: 'output_node', label: 'Output', icon: Flag, colorVar: 'var(--color-royal-gold)', description: 'Explicit output endpoint' },
            { type: 'script', nodeType: 'script_node', label: 'Script', icon: Terminal, colorVar: 'var(--color-matrix-green)', description: 'Run Python code' },
            { type: 'sandbox', nodeType: 'sandbox_node', label: 'Sandbox', icon: Terminal, colorVar: '#F97316', description: 'Run isolated Python code' },
            { type: 'hitl', nodeType: 'hitl_node', label: 'HITL', icon: Hand, colorVar: 'var(--color-alert-amber)', description: 'User approval' },
            { type: 'merge', nodeType: 'merge_node', label: 'Merge', icon: GitMerge, colorVar: 'var(--color-electric-cyan)', description: 'Merge branches' },
            { type: 'api', nodeType: 'api_node', label: 'API', icon: Globe, colorVar: 'var(--color-network-blue)', description: 'HTTP Request' },
            { type: 'subgraph', nodeType: 'subgraph_node', label: 'SubGraph', icon: Layers, colorVar: 'var(--color-royal-gold)', description: 'Nested pipeline' },
        ],
    },
]
