// A key frame image that is asked for again when it does not load.
import React, {useEffect, useRef, useState} from 'react';

const RETRY_MS = 3000, RETRIES = 3;

// The picture itself, asked for again when it does not load (it may still be on its way).
export function Photo({url, alt, onGone = () => {}}) {
  const [tries, setTries] = useState(0);
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);
  const failed = () => {
    if (tries >= RETRIES) { onGone(); return; }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setTries(n => n + 1), RETRY_MS);
  };
  return <img key={tries} src={tries ? `${url}${url.includes('?') ? '&' : '?'}r=${tries}` : url} alt={alt} onError={failed}/>;
}
