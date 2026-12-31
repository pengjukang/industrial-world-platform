/** Hands a file to the browser's downloads. */
export function download(name: string, content: Blob) {
  const url = URL.createObjectURL(content)
  Object.assign(document.createElement('a'), { href: url, download: name }).click()
  // Some browsers read the file a little later.
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}
