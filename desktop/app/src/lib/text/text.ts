/** A line as the book prints it: without the placeholder tags (<t1>…</t1>, <t2/>) that carry its
 * formatting, and with the three characters stored escaped beside them (segment/placeholder.py). */
export function stripTags(text: string): string {
  return text
    .replace(/<\/?t\d+\/?>/g, '')
    .replaceAll('&lt;', '<')
    .replaceAll('&gt;', '>')
    .replaceAll('&amp;', '&') // last: "&amp;lt;" is the text "&lt;"
}
