import { useCallback, useState } from 'react'
import { useTimeout } from '../../../hooks/useTimeout'

export interface ConnectorFeedbackState {
  error: string | null
  success: string | null
  notice: string | null
  clearError: () => void
  clearSuccess: () => void
  clearNotice: () => void
  clearAll: () => void
  showError: (message: string, autoClearMs?: number) => void
  showSuccess: (message: string, autoClearMs?: number) => void
  showNotice: (message: string, autoClearMs?: number) => void
}

export function useConnectorFeedback(): ConnectorFeedbackState {
  const [error, setErrorState] = useState<string | null>(null)
  const [success, setSuccessState] = useState<string | null>(null)
  const [notice, setNoticeState] = useState<string | null>(null)
  const { set: scheduleErrorClear, clear: clearErrorSchedule } = useTimeout()
  const { set: scheduleSuccessClear, clear: clearSuccessSchedule } = useTimeout()
  const { set: scheduleNoticeClear, clear: clearNoticeSchedule } = useTimeout()

  const clearError = useCallback(() => {
    clearErrorSchedule()
    setErrorState(null)
  }, [clearErrorSchedule])

  const clearSuccess = useCallback(() => {
    clearSuccessSchedule()
    setSuccessState(null)
  }, [clearSuccessSchedule])


  const clearNotice = useCallback(() => {
    clearNoticeSchedule()
    setNoticeState(null)
  }, [clearNoticeSchedule])

  const clearAll = useCallback(() => {
    clearError()
    clearSuccess()
    clearNotice()
  }, [clearError, clearNotice, clearSuccess])

  const showError = useCallback(
    (message: string, autoClearMs?: number) => {
      clearErrorSchedule()
      clearSuccessSchedule()
      clearNoticeSchedule()
      setSuccessState(null)
      setNoticeState(null)
      setErrorState(message)
      if (autoClearMs && autoClearMs > 0) {
        scheduleErrorClear(() => {
          setErrorState(null)
        }, autoClearMs)
      }
    },
    [clearErrorSchedule, clearNoticeSchedule, clearSuccessSchedule, scheduleErrorClear]
  )

  const showSuccess = useCallback(
    (message: string, autoClearMs?: number) => {
      clearSuccessSchedule()
      clearErrorSchedule()
      clearNoticeSchedule()
      setErrorState(null)
      setNoticeState(null)
      setSuccessState(message)
      if (autoClearMs && autoClearMs > 0) {
        scheduleSuccessClear(() => {
          setSuccessState(null)
        }, autoClearMs)
      }
    },
    [clearErrorSchedule, clearNoticeSchedule, clearSuccessSchedule, scheduleSuccessClear]
  )


  const showNotice = useCallback(
    (message: string, autoClearMs?: number) => {
      clearNoticeSchedule()
      clearErrorSchedule()
      clearSuccessSchedule()
      setErrorState(null)
      setSuccessState(null)
      setNoticeState(message)
      if (autoClearMs && autoClearMs > 0) {
        scheduleNoticeClear(() => {
          setNoticeState(null)
        }, autoClearMs)
      }
    },
    [clearErrorSchedule, clearNoticeSchedule, clearSuccessSchedule, scheduleNoticeClear]
  )

  return {
    error,
    success,
    notice,
    clearError,
    clearSuccess,
    clearNotice,
    clearAll,
    showError,
    showSuccess,
    showNotice,
  }
}
