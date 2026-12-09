export function libraryPdfUrl(itemId: string) {
  return `/api/v1/library/${encodeURIComponent(itemId)}/original?inline=1`;
}

export function PdfOriginalFrame({ src, title, className, onLoad }: {
  src: string;
  title: string;
  className: string;
  onLoad?: () => void;
}) {
  return <iframe className={className} src={src} title={title} referrerPolicy="no-referrer" onLoad={onLoad} />;
}
