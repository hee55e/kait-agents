import { useId, useState, type FormEvent } from 'react'
import { Check, Globe2, LockKeyhole, ShieldCheck } from 'lucide-react'
import './browserAuthChatFixture.css'

// Visual Lab only. No connector, credential storage, telemetry, or network submission.
export default function BrowserAuthChatFixture() {
  const id = useId()
  const [step, setStep] = useState<'login' | 'otp' | 'done'>('login')
  const [rejected, setRejected] = useState(false)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    if (step === 'login') {
      form.reset()
      setStep('otp')
    } else if (step === 'otp') {
      const accepted = new FormData(form).get('code') === '123456'
      form.reset()
      setRejected(!accepted)
      if (accepted) setStep('done')
      else form.querySelector('input')?.focus()
    }
  }

  return (
    <section className="browser-auth-fixture" lang="ko" aria-label="브라우저 협업 채팅 미리보기">
      <header><strong>Aria</strong><span>가상 사이트 · 화면 시험</span></header>
      <div className="browser-auth-dialogue">
        <p className="browser-auth-owner">내 문서함에서 지난달 보고서 찾아줘.</p>
        <p className="browser-auth-reply">문서함을 열었는데 로그인이 필요해. 여기서 입력해 주면 찾던 작업을 이어갈게.</p>
        {step === 'done' ? (
          <div className="browser-auth-done" role="status"><Check size={17} /> 인증 확인 · 보고서 찾는 중</div>
        ) : (
          <form key={step} onSubmit={submit} aria-labelledby={`${id}-title`}>
            <div className="browser-auth-heading">
              {step === 'login' ? <Globe2 size={23} /> : <ShieldCheck size={23} />}
              <div><h2 id={`${id}-title`}>{step === 'login' ? '문서함 로그인' : '문서함 인증번호'}</h2><span>docs.example.test</span></div>
            </div>
            {step === 'login' ? <>
              <label>이메일<input placeholder="demo@example.test" name="demo-account" type="email" autoComplete="off" required /></label>
              <label>비밀번호<input placeholder="아무 테스트 문자열" name="demo-password" type="password" autoComplete="off" required /></label>
            </> : <>
              <label>6자리 인증번호<input aria-invalid={rejected} aria-describedby={rejected ? `${id}-error` : undefined} placeholder="예: 123456" name="code" inputMode="numeric" autoComplete="off" pattern="[0-9]{6}" maxLength={6} required autoFocus /></label>
              {rejected && <p id={`${id}-error`} role="alert" className="browser-auth-error">인증번호가 틀렸어. 다시 입력해 줘.</p>}
            </>}
            <button type="submit">{step === 'login' ? '로그인' : '확인'}</button>
            <small><LockKeyhole size={14} /> 화면 시험용이야. 실제 로그인 정보는 입력하지 마.</small>
          </form>
        )}
      </div>
    </section>
  )
}
