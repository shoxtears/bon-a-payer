"use client";

export default function Broken({ reset }: { reset: () => void }) {
  return (
    <div className="failure" role="alert">
      <h1>This page could not be shown</h1>
      <p>Nothing is known about the last action. Read the state again before you repeat it.</p>
      <p>
        <button type="button" onClick={reset}>
          Read again
        </button>
      </p>
    </div>
  );
}
