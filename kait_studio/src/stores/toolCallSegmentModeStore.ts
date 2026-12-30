import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import {
  DEFAULT_TOOL_CALL_SEGMENT_MODES,
  detectMatchingToolCallSegmentPreset,
  findToolCallSegmentPresetById,
  normalizeToolCallSegmentModes,
  type ToolCallSegmentFamily,
  type ToolCallSegmentMode,
  type ToolCallSegmentModeMap,
  type ToolCallSegmentPresetId,
} from '../components/chat/blocks/tool_call/segmentModes'

interface ToolCallSegmentModeState {
  modes: ToolCallSegmentModeMap
  activePresetId: ToolCallSegmentPresetId | null
  setFamilyMode: (family: ToolCallSegmentFamily, mode: ToolCallSegmentMode) => void
  applyPreset: (presetId: ToolCallSegmentPresetId) => void
  resetModes: () => void
}

export const useToolCallSegmentModeStore = create<ToolCallSegmentModeState>()(
  persist(
    (set, get) => ({
      modes: normalizeToolCallSegmentModes(DEFAULT_TOOL_CALL_SEGMENT_MODES),
      activePresetId: detectMatchingToolCallSegmentPreset(DEFAULT_TOOL_CALL_SEGMENT_MODES),

      setFamilyMode: (family, mode) => {
        const nextModes = normalizeToolCallSegmentModes({ ...get().modes, [family]: mode })
        set({
          modes: nextModes,
          activePresetId: detectMatchingToolCallSegmentPreset(nextModes),
        })
      },

      applyPreset: (presetId) => {
        const preset = findToolCallSegmentPresetById(presetId)
        if (!preset) return
        set({
          modes: normalizeToolCallSegmentModes(preset.modes),
          activePresetId: preset.id,
        })
      },

      resetModes: () => {
        set({
          modes: normalizeToolCallSegmentModes(DEFAULT_TOOL_CALL_SEGMENT_MODES),
          activePresetId: detectMatchingToolCallSegmentPreset(DEFAULT_TOOL_CALL_SEGMENT_MODES),
        })
      },
    }),
    {
      name: 'kait-tool-call-segment-modes',
      version: 2,
      migrate: (persistedState) => {
        const state = (persistedState ?? {}) as { modes?: unknown; activePresetId?: ToolCallSegmentPresetId | null }
        const modes = normalizeToolCallSegmentModes(state.modes)
        return {
          ...state,
          modes,
          activePresetId: detectMatchingToolCallSegmentPreset(modes),
        }
      },
      partialize: (state) => ({
        modes: normalizeToolCallSegmentModes(state.modes),
        activePresetId: state.activePresetId,
      }),
    }
  )
)
