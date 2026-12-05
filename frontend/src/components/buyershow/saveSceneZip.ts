const NAME = 'merchant-scenes.zip'

type SavePicker = (options: { suggestedName: string }) => Promise<{
  createWritable: () => Promise<{ write: (data: Blob) => Promise<void>; close: () => Promise<void>; abort: () => Promise<void> }>
}>

export async function saveSceneZip(load: () => Promise<Blob>) {
  const picker = (window as Window & { showSaveFilePicker?: SavePicker }).showSaveFilePicker
  if (picker) {
    let handle: Awaited<ReturnType<SavePicker>> | undefined
    try {
      handle = await picker.call(window, { suggestedName: NAME })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      if (!(error instanceof DOMException && error.name === 'SecurityError')) throw error
    }
    if (handle) {
      const blob = await load()
      const writer = await handle.createWritable()
      try {
        await writer.write(blob)
        await writer.close()
      } catch (error) {
        await writer.abort().catch(() => {})
        throw error
      }
      return
    }
  }
  const url = URL.createObjectURL(await load())
  const link = document.createElement('a')
  link.href = url
  link.download = NAME
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
