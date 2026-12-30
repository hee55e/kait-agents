const getAuthToken = (): string | null => {
  try {
    return localStorage.getItem('kait_token')
  } catch {
    return null
  }
}

function buildAuthHeaders(token: string | null): HeadersInit {
  if (!token) return {}
  return { Authorization: `Bearer ${token}` }
}

async function readErrorDetail(response: Response): Promise<string | null> {
  try {
    const payload = await response.clone().json() as Record<string, unknown>
    const detail = payload?.detail
    if (typeof detail === 'string' && detail.trim().length > 0) {
      return detail.trim()
    }
  } catch {
    // Ignore JSON parsing errors
  }

  try {
    const text = await response.text()
    if (text.trim().length > 0) {
      return text.trim()
    }
  } catch {
    // Ignore body read errors
  }

  return null
}

export async function sendTerminalInput(
  terminalId: string,
  input: string,
  addNewline: boolean
): Promise<void> {
  const token = getAuthToken()
  const response = await fetch(`/api/terminal/${encodeURIComponent(terminalId)}/send`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...buildAuthHeaders(token),
    },
    body: JSON.stringify({
      input,
      add_newline: addNewline,
    }),
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `Failed to send terminal input (${response.status})`)
  }
}

export async function closeTerminal(
  terminalId: string
): Promise<boolean> {
  const token = getAuthToken()
  const response = await fetch(`/api/terminal/${encodeURIComponent(terminalId)}`, {
    method: 'DELETE',
    headers: buildAuthHeaders(token),
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `Failed to close terminal (${response.status})`)
  }

  return true
}
