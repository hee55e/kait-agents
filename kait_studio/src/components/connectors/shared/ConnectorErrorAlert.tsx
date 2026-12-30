import { AlertCircle } from 'lucide-react'

interface ConnectorErrorAlertProps {
  message: string | null
}

export function ConnectorErrorAlert({ message }: ConnectorErrorAlertProps) {
  if (!message) return null
  return (
    <div className="flex items-center gap-2 p-3 border rounded-lg text-sm text-ide-error">
      <AlertCircle size={16} />
      {message}
    </div>
  )
}
