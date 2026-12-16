import { useEffect, useRef } from "react";

// A page picture with boxes drawn over it. Boxes are fractions of the page (0..1), so they scale with the image.
export default function PageImage({ ws, docId, page, boxes = [], onBoxClick }) {
  const frame = useRef();
  const activeKey = JSON.stringify(boxes.find((b) => b.active)?.bbox || null);
  useEffect(() => { frame.current?.querySelector(".box.active")?.scrollIntoView({ block: "center", behavior: "smooth" }); }, [page, activeKey]);
  if (!page) return null;
  return (
    <div className="page-image" ref={frame}>
      <img src={`/api/ws/${ws}/documents/${docId}/pages/${page}/image`} alt={`Page ${page}`} />
      {boxes.map((b, i) => b.bbox && (
        <button
          key={i}
          className={`box ${b.active ? "active" : ""} ${b.kind || ""}`}
          title={b.label}
          aria-label={b.label || "Highlighted region"}
          tabIndex={onBoxClick ? 0 : -1}
          onClick={onBoxClick ? () => onBoxClick(b) : undefined}
          style={{
            left: `${b.bbox[0] * 100}%`, top: `${b.bbox[1] * 100}%`,
            width: `${(b.bbox[2] - b.bbox[0]) * 100}%`, height: `${(b.bbox[3] - b.bbox[1]) * 100}%`,
          }}
        />
      ))}
    </div>
  );
}
