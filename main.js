// Progress bar
document.addEventListener('DOMContentLoaded', () => {
  const bar = document.getElementById('progress-bar');
  if (bar) {
    window.addEventListener('scroll', () => {
      const st = window.scrollY, dh = document.body.scrollHeight - window.innerHeight;
      bar.style.width = (dh > 0 ? (st / dh) * 100 : 0) + '%';
    });
  }
});

// Contact form
async function sendMsg(nId, eId, mId, fsId) {
  const name = document.getElementById(nId).value.trim();
  const email = document.getElementById(eId).value.trim();
  const message = document.getElementById(mId).value.trim();
  if (!name || !email || !message) { alert('Please fill in all fields.'); return; }
  const btn = event.target;
  btn.textContent = 'Sending...';
  btn.disabled = true;
  try {
    await fetch('https://formspree.io/f/xojbzpwr', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, email, message })
    });
    document.getElementById(fsId).style.display = 'block';
    btn.textContent = '✓ Sent!';
  } catch (e) {
    btn.textContent = 'Send Message →';
    btn.disabled = false;
    alert('Something went wrong. Please try again.');
  }
}
