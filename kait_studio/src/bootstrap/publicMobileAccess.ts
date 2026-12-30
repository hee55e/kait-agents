import {
  PUBLIC_MOBILE_FLAG,
  PUBLIC_MOBILE_NATIVE_PICKER_READY_FLAG,
  shouldBootstrapPublicMobileSession,
  stashPendingMobilePublicNativeUpload,
} from '../utils/mobilePublic'

if (typeof window !== 'undefined') {
  try {
    const currentUrl = new URL(window.location.href)
    const incomingToken = currentUrl.searchParams.get('kait_token')?.trim() || ''
    const nativePickerReady = currentUrl.searchParams.get('native_picker_ready') === '1'
    const nativeUploadedImageUrl = currentUrl.searchParams.get('native_uploaded_image_url')?.trim() || ''
    const nativeUploadedImageName = currentUrl.searchParams.get('native_uploaded_image_name')?.trim() || ''
    const nativeUploadedImageMime = currentUrl.searchParams.get('native_uploaded_image_mime')?.trim() || ''
    const shouldPersistPublicMobileSession = shouldBootstrapPublicMobileSession({
      search: currentUrl.search,
      hostname: currentUrl.hostname,
    })

    if (shouldPersistPublicMobileSession) {
      window.sessionStorage.setItem(PUBLIC_MOBILE_FLAG, 'true')
    } else {
      window.sessionStorage.removeItem(PUBLIC_MOBILE_FLAG)
      window.sessionStorage.removeItem(PUBLIC_MOBILE_NATIVE_PICKER_READY_FLAG)
    }

    if (nativePickerReady) {
      window.sessionStorage.setItem(PUBLIC_MOBILE_NATIVE_PICKER_READY_FLAG, 'true')
      currentUrl.searchParams.delete('native_picker_ready')
    }

    if (nativeUploadedImageUrl) {
      stashPendingMobilePublicNativeUpload({
        url: nativeUploadedImageUrl,
        filename: nativeUploadedImageName,
        mime: nativeUploadedImageMime,
      })
      currentUrl.searchParams.delete('native_uploaded_image_url')
      currentUrl.searchParams.delete('native_uploaded_image_name')
      currentUrl.searchParams.delete('native_uploaded_image_mime')
    }

    if (incomingToken) {
      window.localStorage.setItem('kait_token', incomingToken)
      currentUrl.searchParams.delete('kait_token')
      window.history.replaceState(window.history.state, '', `${currentUrl.pathname}${currentUrl.search}${currentUrl.hash}`)
    }
  } catch (error) {
    console.warn('[Bootstrap] Failed to prepare public mobile access state:', error)
  }
}

export {}
