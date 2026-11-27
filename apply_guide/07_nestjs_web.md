# 07 — 웹 백엔드를 NestJS(TypeScript)로 만들 때

이 문서는 **웹 담당자**가 읽는다. 짧은 문장으로 썼다. 위에서 아래로 따라 하면 된다.
먼저 `06_split_repos_easy.md`의 1번(그림)과 7번(웹과 Main 사이의 약속)을 읽는다.

데모의 웹은 Python(FastAPI)이다. 파일은 `web/app.py`, `web/index.html`, `web/flow.js`다.
**코드는 옮기지 않는다. 동작만 옮긴다.** 이 문서는 그 동작을 NestJS로 어떻게 만드는지 적었다.

## 먼저 읽을 것 — 이미 만들어진 것이 있으면 그것이 우선이다

회사 프로젝트에 아래가 **이미 있으면**, 이 문서의 예시를 따라 새로 만들지 않는다. 있는 것을 쓴다.

| 이미 있는 것 | 할 일 |
|---|---|
| 로그인(사내 인증), 권한 확인 | 그 가드를 쓴다. 4-6의 `AuthGuard`·`AdminGuard`는 **자리 표시용 예시**다. 새로 만들지 않는다 |
| Main이 내주는 주소와 응답 | **실제 주소와 실제 응답 모양이 기준이다.** 1번(주소)과 2번(타입)은 데모를 보고 쓴 제안이다. 이름이나 칸이 다르면 실제 것을 따르고, 타입을 거기에 맞춘다 |
| **사내 DB와 그 스키마** (테이블·컬럼) | **지금 있는 스키마를 그대로 따른다.** 테이블을 새로 만들거나 컬럼을 바꾸지 않는다. 질문·답 기록, 좋음/나쁨, 추적 번호의 주인도 이미 있는 테이블에 맞춰 넣는다. 아래 "DB는 사내 스키마를 따른다"를 본다 |
| **비밀 값 관리** (키·토큰을 두는 곳) | 기존 시스템의 방식을 따른다. 4-1의 `.env` 예시는 **자리 표시용**이다. 데모의 `.env`와 `ANTHROPIC_API_KEY`는 가져오지 않는다. 웹 백엔드는 LLM을 부르지 않으므로 LLM 키가 필요 없다 — 웹 저장소에 LLM 키를 두지 않는다 |
| 추적 번호의 주인을 저장하는 곳 | 그 저장소를 쓴다. 4-5의 메모리 예시는 쓰지 않는다 |
| 화면 디자인, 공통 컴포넌트 | 그것을 쓴다. 이 문서에는 화면 모양이 없다 |
| 폴더 구조, HTTP 호출 방식, 오류 처리 방식 | 기존 코드의 규칙을 따른다. 3번의 폴더 구조는 아무것도 없을 때의 예시다 |

시작하기 전에 기존 코드를 먼저 읽는다. 위 일곱 가지가 있는지 확인한다. 있는지 모르겠으면 사람에게 묻는다.

### DB는 사내 스키마를 따른다

1. **먼저 스키마를 받는다.** 테이블 정의(DDL)나 스키마 문서를 사람에게 달라고 한다. 받기 전에는 DB 코드를 쓰지 않는다.
2. **있는 테이블·컬럼 이름을 그대로 쓴다.** 이 문서나 데모의 이름(`qa_turn`, `qa_feedback`, `trace_id` 컬럼 등)은 데모의 것이다. 사내 이름이 다르면 사내 이름을 쓴다.
3. **테이블을 만들지 않는다. 컬럼을 추가·변경·삭제하지 않는다.** 마이그레이션 파일도 만들지 않는다. ORM의 "스키마 자동 맞춤"(예: TypeORM `synchronize: true`)은 **끈다.**
4. **넣을 자리가 없으면 멈추고 묻는다.** 저장할 값(예: 좋음/나쁨의 이유)에 맞는 컬럼이 없으면, 임의로 다른 컬럼에 넣거나 새 컬럼을 만들지 않는다. 무엇이 모자란지 적어서 사람에게 알린다. 스키마 변경은 DB 담당자가 정한다.
5. **컬럼의 뜻을 추측하지 않는다.** 이름만 보고 뜻을 정하지 않는다. 모르면 묻는다.
6. **타입·길이·필수 여부를 스키마에 맞춘다.** 입력 검사(4-3의 길이 제한 등)도 컬럼 길이에 맞게 고친다.
7. 테스트에서도 같은 스키마를 쓴다. 테스트용으로 다른 모양의 테이블을 만들지 않는다.

구현이 어떻게 되어 있든 **그대로 지킬 것은 아래 동작 규칙 여섯 가지**다. 이 문서에서 가져갈 것은 이것이다.

1. 사용자 번호와 부서는 **로그인에서만** 꺼낸다. 브라우저가 보낸 값을 쓰지 않는다.
2. **본인 것만** 보여 준다. 남의 추적 번호로 답·진행 상태·취소를 부르면 403.
3. 한 번에 기다리는 시간은 **20초 이하**다. 긴 연결 하나로 답을 기다리지 않는다.
4. 오류 원문(주소, 오류 코드, 스택)을 **화면에 보내지 않는다.** Main이 준 "확인할 점" 문장만 쓴다.
5. "확인할 점"(`limits`)은 **답 위에** 둔다.
6. **새로고침하면 이어받는다.** 진행 중인 추적 번호를 적어 두고 다시 묻는다.

---

## 0. 웹 백엔드가 하는 일은 네 가지뿐이다

1. **누가 질문했는지 정한다.** 로그인 정보에서 사용자 번호와 부서를 꺼낸다.
2. **Main에 전달한다.** 질문을 Main에 넘기고, 답·진행 상태를 Main에서 받아 브라우저에 준다.
3. **본인 것만 보여 준다.** 남의 답, 남의 진행 상태는 막는다.
4. **화면 파일을 준다.**

하지 **않는** 일:

- LLM을 부르지 않는다.
- 조회 agent나 분석 agent를 직접 부르지 않는다. **Main만 부른다.**
- 답을 고치거나 요약하지 않는다. Main이 준 것을 그대로 준다.
- 데이터베이스(업무 데이터)를 직접 조회하지 않는다.

---

## 1. 만들 주소 목록

브라우저가 부르는 주소(왼쪽)와, 그때 웹 백엔드가 Main에 부르는 주소(오른쪽)다.

| 브라우저 → 웹 백엔드 | 웹 백엔드 → Main | 하는 일 |
|---|---|---|
| `POST /api/chat/submit` | `POST /chat/submit` | 질문 접수. 추적 번호를 받는다 |
| `GET /api/chat/result/:traceId?wait=20` | `GET /chat/result/{trace_id}` | 답이 나왔나 확인 |
| `GET /api/chat/progress/:traceId?after=0&wait=20` | `GET /chat/progress/{trace_id}` | 진행 상태 |
| `POST /api/chat/cancel/:traceId` | `POST /chat/cancel/{trace_id}` | 취소 |
| `POST /api/chat/feedback/:traceId` | `POST /chat/feedback/{trace_id}` | 좋음/나쁨 |
| `GET /api/chat/flow/:traceId` | `GET /chat/flow/{trace_id}` | 흐름도 자료 (본인·관리자) |
| `GET /api/admin/traces` | `GET /admin/traces` | 요청 목록 (**관리자만**) |
| `GET /api/health` | `GET /health` | 살아 있나 |

오른쪽 주소 중 `/chat/submit`과 `/health`는 데모의 Main에 이미 있다.
나머지는 **Main 담당자가 새로 만들어야 한다.** 먼저 Main 담당자와 이 표를 확정한다.
(데모에서는 웹이 파일을 직접 읽어서 Main에 이 주소들이 없다. `06`의 7번 참고.)

---

## 2. 주고받는 JSON의 모양 (TypeScript 타입)

`src/agent/types.ts`에 둔다. **칸 이름을 바꾸지 않는다.** Main이 주는 이름 그대로 쓴다 (`trace_id`처럼 밑줄이 있어도 그대로).

```ts
// 웹 백엔드 → Main : 질문 접수
export interface ChatSubmitRequest {
  message: string;
  session_id?: string;   // 대화 번호. 처음에는 비운다. Main이 돌려준 값을 다음 질문에 다시 보낸다
  user_id: string;       // 로그인에서 꺼낸 값. 브라우저가 보낸 값을 쓰지 않는다
  dept?: string;         // 로그인에서 꺼낸 부서
  trace_id?: string;     // 비워도 된다. Main이 만든다
}

// Main → 웹 백엔드 : 접수 결과
export interface ChatSubmitResponse {
  status: 'accepted' | 'done';   // done = 바로 답이 정해진 경우 (예: 같은 대화가 처리 중)
  trace_id: string;
  session_id: string;
  result?: ChatResult;           // status가 done일 때만
}

// 답 조회
export interface ChatResultResponse {
  trace_id: string;
  status: 'running' | 'done' | 'error' | 'lost';   // lost = 처리하던 서버가 죽음. 사용자에게 "다시 질문해 주세요"
  result?: ChatResult;
}

export interface ChatResult {
  trace_id: string;
  session_id: string;
  answer: string;                // 마크다운 문장. 그대로 화면에 그린다
  steps: Step[];                 // 어느 agent를 어떤 순서로 불렀나
  artifacts: Artifact[];         // 표·차트 같은 결과물의 번호
  limits: Limit[];               // "확인할 점" — 답 위에 보여 준다
  freshness: { today?: string; fetched_at?: string } | null;   // 데이터 기준 시점
  notes: Note[];                 // "어떻게 찾았나"
  suggestions: Suggestion[];     // 다음 질문 추천
}

export interface Step {
  agent: string;
  status: 'ok' | 'missing_info' | 'not_allowed' | 'system' | 'blocked' | 'cancelled';
  elapsed_ms: number;
  artifacts: Artifact[];
  error?: { code?: string; http?: number } | null;
}

export interface Artifact { kind: string; id: string; summary: string; }
export interface Limit { kind: string; text: string; code?: string; retry?: boolean; }
export interface Note { kind: string; text: string; agent?: string; }
export interface Suggestion { label: string; message: string; }

// 진행 상태 한 줄
export interface ProgressEvent {
  seq: number;                   // 번호. 다음에 물을 때 after에 넣는다
  ts: number;
  agent: string;
  depth: number;
  kind: 'start' | 'end' | 'info' | 'blocked';
  step: string;
  label: string;                 // 사용자에게 보여 줄 문장
  status?: string;
  elapsed_ms?: number;
}
export interface ProgressResponse { trace_id: string; events: ProgressEvent[]; done: boolean; }
```

`steps`의 `task`(지시문)와 `output`은 화면에 주지 않는다. 내부 내용이다. 관리자 화면에서만 본다.

---

## 3. 폴더 구조

```
src/
  main.ts
  app.module.ts
  auth/
    auth.guard.ts          // 로그인 확인. 사용자 번호·부서를 요청에 붙인다
    admin.guard.ts         // 관리자인지 확인
    current-user.ts        // @CurrentUser() 데코레이터
  agent/
    types.ts               // 2번의 타입
    main-client.service.ts // Main을 부르는 곳. Main을 부르는 코드는 여기에만 둔다
    error-text.ts          // 오류 코드 → 사용자용 문장
  chat/
    chat.module.ts
    chat.controller.ts     // 1번 표의 /api/chat/*
    chat.dto.ts            // 입력 검사
    ownership.service.ts   // 이 추적 번호가 이 사용자의 것인가
  admin/
    admin.controller.ts    // /api/admin/*
```

규칙 하나: **Main을 부르는 코드는 `main-client.service.ts`에만 둔다.** 다른 곳에서 HTTP를 직접 쓰지 않는다. 그래야 주소·시간 제한·오류 처리가 한 곳에 있다.

---

## 4. 따라 만들기

### 4-1. 설정값 (예시 — 기존 시스템의 설정·비밀 관리 방식이 있으면 그것을 따른다)

```
MAIN_AGENT_URL=http://main-agent.internal:3700
MAIN_SERVICE_TOKEN=          # 웹 백엔드가 Main에 보내는 토큰. 저장소에 올리지 않는다
MAIN_SUBMIT_TIMEOUT_MS=10000
LONG_POLL_MAX_S=20           # 프록시의 조용한 연결 제한(보통 60초)보다 짧게
```

### 4-2. Main을 부르는 곳

```ts
// src/agent/main-client.service.ts
import { Injectable, ServiceUnavailableException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { HttpService } from '@nestjs/axios';
import { firstValueFrom } from 'rxjs';
import { ChatSubmitRequest, ChatSubmitResponse, ChatResultResponse, ProgressResponse } from './types';

@Injectable()
export class MainClientService {
  private readonly base: string;
  private readonly token: string;

  constructor(private readonly http: HttpService, config: ConfigService) {
    this.base = config.getOrThrow<string>('MAIN_AGENT_URL');
    this.token = config.getOrThrow<string>('MAIN_SERVICE_TOKEN');
  }

  private headers() {
    return { Authorization: `Bearer ${this.token}` };
  }

  // 접수: 짧게 끝난다. 10초 안에 답이 없으면 Main이 죽은 것이다
  async submit(body: ChatSubmitRequest): Promise<ChatSubmitResponse> {
    return this.call<ChatSubmitResponse>('post', '/chat/submit', body, 10_000);
  }

  // 답 조회: Main이 waitS초까지 기다렸다가 답한다(롱 폴링). 우리 시간 제한은 그보다 5초 길게
  async result(traceId: string, userId: string, waitS: number): Promise<ChatResultResponse> {
    const q = `?user_id=${encodeURIComponent(userId)}&wait=${waitS}`;
    return this.call<ChatResultResponse>('get', `/chat/result/${encodeURIComponent(traceId)}${q}`, undefined, (waitS + 5) * 1000);
  }

  async progress(traceId: string, userId: string, after: number, waitS: number): Promise<ProgressResponse> {
    const q = `?user_id=${encodeURIComponent(userId)}&after=${after}&wait=${waitS}`;
    return this.call<ProgressResponse>('get', `/chat/progress/${encodeURIComponent(traceId)}${q}`, undefined, (waitS + 5) * 1000);
  }

  async cancel(traceId: string, userId: string): Promise<{ cancelled: boolean }> {
    return this.call('post', `/chat/cancel/${encodeURIComponent(traceId)}`, { user_id: userId }, 5_000);
  }

  private async call<T>(method: 'get' | 'post', path: string, body: unknown, timeoutMs: number): Promise<T> {
    try {
      const res = await firstValueFrom(
        this.http.request<T>({ method, url: this.base + path, data: body, headers: this.headers(), timeout: timeoutMs }),
      );
      return res.data;
    } catch (e) {
      // 오류 원문(주소, 스택)을 브라우저에 보내지 않는다. 로그에만 남긴다
      console.error('[main-client]', path, e instanceof Error ? e.message : e);
      throw new ServiceUnavailableException('지금 답을 받을 수 없습니다. 잠시 후 다시 시도해 주세요.');
    }
  }
}
```

### 4-3. 입력 검사

```ts
// src/chat/chat.dto.ts
import { IsOptional, IsString, MaxLength, MinLength, Matches } from 'class-validator';

export class ChatSubmitDto {
  @IsString() @MinLength(1) @MaxLength(4000)
  message!: string;

  @IsOptional() @IsString() @Matches(/^[A-Za-z0-9_-]{1,64}$/)
  sessionId?: string;
}

export class FeedbackDto {
  @IsString() @Matches(/^(up|down)$/)
  rating!: 'up' | 'down';

  @IsOptional() @IsString({ each: true })
  reasons?: string[];

  @IsOptional() @IsString() @MaxLength(1000)
  comment?: string;
}
```

`main.ts`에서 검사를 켠다.

```ts
// src/main.ts
import { NestFactory } from '@nestjs/core';
import { ValidationPipe } from '@nestjs/common';
import { AppModule } from './app.module';

async function bootstrap() {
  const app = await NestFactory.create(AppModule);
  app.useGlobalPipes(new ValidationPipe({ whitelist: true, forbidNonWhitelisted: true }));
  await app.listen(process.env.PORT ?? 3000);
}
bootstrap();
```

`whitelist: true`가 중요하다. 브라우저가 `user_id`나 `dept`를 몰래 넣어 보내도 버려진다.

### 4-4. 주소 (컨트롤러)

```ts
// src/chat/chat.controller.ts
import { Body, Controller, Get, Param, ParseIntPipe, Post, Query, UseGuards, BadRequestException } from '@nestjs/common';
import { AuthGuard } from '../auth/auth.guard';
import { CurrentUser, User } from '../auth/current-user';
import { MainClientService } from '../agent/main-client.service';
import { OwnershipService } from './ownership.service';
import { ChatSubmitDto } from './chat.dto';

const TRACE = /^tr-[a-z0-9-]{6,40}$/;
const LONG_POLL_MAX_S = 20;

@Controller('api/chat')
@UseGuards(AuthGuard)                       // 로그인한 사람만
export class ChatController {
  constructor(private readonly main: MainClientService, private readonly owner: OwnershipService) {}

  @Post('submit')
  async submit(@Body() dto: ChatSubmitDto, @CurrentUser() user: User) {
    const res = await this.main.submit({
      message: dto.message,
      session_id: dto.sessionId,
      user_id: user.id,                     // 로그인에서 꺼낸 값
      dept: user.dept,
    });
    await this.owner.remember(res.trace_id, user.id);   // 이 추적 번호의 주인을 적어 둔다
    return res;
  }

  @Get('result/:traceId')
  async result(@Param('traceId') traceId: string, @Query('wait') wait = '0', @CurrentUser() user: User) {
    await this.check(traceId, user);
    const waitS = Math.min(Math.max(Number(wait) || 0, 0), LONG_POLL_MAX_S);
    return this.main.result(traceId, user.id, waitS);
  }

  @Get('progress/:traceId')
  async progress(
    @Param('traceId') traceId: string,
    @Query('after', new ParseIntPipe({ optional: true })) after = 0,
    @Query('wait') wait = '0',
    @CurrentUser() user: User,
  ) {
    await this.check(traceId, user);
    const waitS = Math.min(Math.max(Number(wait) || 0, 0), LONG_POLL_MAX_S);
    return this.main.progress(traceId, user.id, after, waitS);
  }

  @Post('cancel/:traceId')
  async cancel(@Param('traceId') traceId: string, @CurrentUser() user: User) {
    await this.check(traceId, user);
    return this.main.cancel(traceId, user.id);
  }

  // 모양이 맞는 번호인가 + 본인 것인가
  private async check(traceId: string, user: User) {
    if (!TRACE.test(traceId)) throw new BadRequestException('잘못된 요청 번호입니다.');
    await this.owner.assertOwner(traceId, user.id);     // 아니면 403을 던진다
  }
}
```

### 4-5. 본인 것인지 확인

```ts
// src/chat/ownership.service.ts
import { ForbiddenException, Injectable } from '@nestjs/common';

@Injectable()
export class OwnershipService {
  // 예시는 메모리다. 서버가 여러 대면 공유 저장소(Redis나 DB)에 둔다. 보관 기간은 답 보관 기간과 같게
  private readonly owners = new Map<string, string>();

  async remember(traceId: string, userId: string) {
    this.owners.set(traceId, userId);
  }

  async assertOwner(traceId: string, userId: string) {
    if (this.owners.get(traceId) !== userId) {
      throw new ForbiddenException('본인 요청만 볼 수 있습니다.');   // 없는 번호도 같은 답 — 번호가 있는지 알려 주지 않는다
    }
  }
}
```

Main도 같은 확인을 한다(요청에 `user_id`를 실어 보낸다). **두 곳에서 다 확인한다.** 한쪽이 빠져도 새지 않게.

### 4-6. 로그인 확인과 관리자 확인

```ts
// src/auth/current-user.ts
import { createParamDecorator, ExecutionContext } from '@nestjs/common';

export interface User { id: string; dept: string; isAdmin: boolean; }

export const CurrentUser = createParamDecorator((_data: unknown, ctx: ExecutionContext): User => {
  return ctx.switchToHttp().getRequest().user;
});
```

```ts
// src/auth/auth.guard.ts
import { CanActivate, ExecutionContext, Injectable, UnauthorizedException } from '@nestjs/common';

@Injectable()
export class AuthGuard implements CanActivate {
  async canActivate(ctx: ExecutionContext): Promise<boolean> {
    const req = ctx.switchToHttp().getRequest();
    // 여기에 사내 로그인(SSO) 확인을 넣는다. 사용자 번호·부서·관리자 여부를 사내 시스템에서 가져온다
    const user = await this.resolveFromSession(req);
    if (!user) throw new UnauthorizedException();
    req.user = user;
    return true;
  }

  private async resolveFromSession(_req: unknown): Promise<{ id: string; dept: string; isAdmin: boolean } | null> {
    throw new Error('사내 인증에 맞게 구현할 것');   // 사람에게 물어서 채운다
  }
}
```

```ts
// src/auth/admin.guard.ts
import { CanActivate, ExecutionContext, ForbiddenException, Injectable } from '@nestjs/common';

@Injectable()
export class AdminGuard implements CanActivate {
  canActivate(ctx: ExecutionContext): boolean {
    const user = ctx.switchToHttp().getRequest().user;
    if (!user?.isAdmin) throw new ForbiddenException('관리자만 볼 수 있습니다.');
    return true;
  }
}
```

관리자 주소에는 두 개를 함께 붙인다: `@UseGuards(AuthGuard, AdminGuard)`.
데모는 로그인이 없다. 브라우저가 사용자 번호를 고른다. **그 방식을 옮기지 않는다.**

### 4-7. 모듈

```ts
// src/chat/chat.module.ts
import { Module } from '@nestjs/common';
import { HttpModule } from '@nestjs/axios';
import { ChatController } from './chat.controller';
import { MainClientService } from '../agent/main-client.service';
import { OwnershipService } from './ownership.service';

@Module({
  imports: [HttpModule],
  controllers: [ChatController],
  providers: [MainClientService, OwnershipService],
})
export class ChatModule {}
```

`app.module.ts`에는 `ConfigModule.forRoot({ isGlobal: true })`와 `ChatModule`을 넣는다.

---

## 5. 브라우저 쪽 흐름 (화면 코드)

질문 하나는 이렇게 흐른다.

```
1. POST /api/chat/submit            → trace_id를 받는다
2. 동시에 두 가지를 되풀이한다
   ├ GET /api/chat/progress/{id}?after=N&wait=20   → 진행 상태를 화면에 더한다. N을 마지막 seq로 바꾼다
   └ GET /api/chat/result/{id}?wait=20             → status가 running이면 다시 부른다
3. status가 done이면 답을 그린다. 되풀이를 멈춘다
```

```ts
async function ask(message: string, sessionId?: string) {
  const sub = await post('/api/chat/submit', { message, sessionId });
  if (sub.status === 'done') return sub.result;         // 바로 답이 온 경우
  saveLocal('pending', sub.trace_id);                   // 새로고침해도 이어받게 적어 둔다
  let after = 0;
  let done = false;

  // 진행 상태는 답과 따로 돈다
  (async () => {
    while (!done) {
      const p = await get(`/api/chat/progress/${sub.trace_id}?after=${after}&wait=20`);
      for (const ev of p.events) { showProgress(ev); after = ev.seq; }
      if (p.done) break;
    }
  })();

  while (true) {
    const r = await get(`/api/chat/result/${sub.trace_id}?wait=20`);
    if (r.status === 'running') continue;               // 20초 안에 안 끝났다. 다시 묻는다
    done = true;
    clearLocal('pending');
    if (r.status === 'done') return r.result;
    throw new Error(r.status === 'lost' ? '처리가 중단되었습니다. 다시 질문해 주세요.' : '답을 받지 못했습니다.');
  }
}
```

화면이 꼭 할 것:

- **새로고침하면 이어받는다.** 적어 둔 `trace_id`가 있으면 3번 흐름을 다시 시작한다.
- **취소 버튼.** `POST /api/chat/cancel/{id}`. 바로 멈추지 않는다. "지금 단계가 끝나면 멈춥니다"라고 알린다.
- **"확인할 점"을 답 위에.** `limits`가 있으면 답보다 먼저 보여 준다. 못 한 것, 가정, 확인 안 된 숫자가 여기 온다.
- **기준 시점.** `freshness`를 답 근처에 보여 준다. ("11-24 기준")
- **답은 마크다운이다.** HTML로 바꿀 때 반드시 소독한다(스크립트 제거). 답 안의 글자를 그대로 `innerHTML`에 넣지 않는다.

---

## 6. 오류를 사용자에게 보여 주는 법

Main이 준 `limits`와 `steps[].error.code`만 쓴다. **웹이 오류 문장을 새로 만들지 않는다.**

| 상황 | 화면에 보여 줄 것 |
|---|---|
| `status: done`이고 `limits`에 "못 함"이 있다 | 답 위에 그 문장 그대로. `retry`가 true면 "다시 시도" 버튼 |
| `status: lost` | "처리가 중단되었습니다. 다시 질문해 주세요." |
| 웹 백엔드가 Main에 못 닿았다 (503) | "지금 답을 받을 수 없습니다. 잠시 후 다시 시도해 주세요." |
| 403 | "본인 요청만 볼 수 있습니다." |

보여 주면 **안 되는** 것: 서버 주소, 오류 코드 원문(`ECONNREFUSED`, `WinError`), 스택, SQL, agent 내부 이름.
이런 글자는 서버 로그에만 남긴다. 추적 번호(`trace_id`)는 보여 줘도 된다. 문의할 때 쓴다.

---

## 7. 테스트

Main을 실제로 띄우지 않는다. `MainClientService`를 가짜로 바꾼다.

```ts
// src/chat/chat.controller.spec.ts
import { Test } from '@nestjs/testing';
import { ForbiddenException } from '@nestjs/common';
import { ChatController } from './chat.controller';
import { MainClientService } from '../agent/main-client.service';
import { OwnershipService } from './ownership.service';

describe('ChatController', () => {
  let controller: ChatController;
  const main = {
    submit: jest.fn().mockResolvedValue({ status: 'accepted', trace_id: 'tr-abc12345', session_id: 's1' }),
    result: jest.fn().mockResolvedValue({ trace_id: 'tr-abc12345', status: 'running' }),
  };
  const kim = { id: 'kim01', dept: '공정설계', isAdmin: false };
  const lee = { id: 'lee02', dept: '회로설계', isAdmin: false };

  beforeEach(async () => {
    const mod = await Test.createTestingModule({
      controllers: [ChatController],
      providers: [OwnershipService, { provide: MainClientService, useValue: main }],
    }).compile();
    controller = mod.get(ChatController);
  });

  it('로그인한 사용자 번호를 Main에 보낸다 (브라우저 값이 아니다)', async () => {
    await controller.submit({ message: '수율 알려줘' }, kim);
    expect(main.submit).toHaveBeenCalledWith(expect.objectContaining({ user_id: 'kim01', dept: '공정설계' }));
  });

  it('남의 추적 번호는 403', async () => {
    await controller.submit({ message: '수율 알려줘' }, kim);
    await expect(controller.result('tr-abc12345', '0', lee)).rejects.toThrow(ForbiddenException);
  });

  it('기다리는 시간은 20초를 넘지 않는다', async () => {
    await controller.submit({ message: '수율 알려줘' }, kim);
    await controller.result('tr-abc12345', '999', kim);
    expect(main.result).toHaveBeenCalledWith('tr-abc12345', 'kim01', 20);
  });
});
```

꼭 있어야 하는 테스트 여섯 개:

- [ ] 사용자 번호·부서는 로그인에서 온다. 요청 본문의 값은 무시된다.
- [ ] 남의 추적 번호로 답·진행 상태·취소를 부르면 403.
- [ ] 모양이 틀린 추적 번호는 400.
- [ ] 기다리는 시간은 20초로 잘린다.
- [ ] Main이 죽었을 때 브라우저에 가는 문장에 주소·오류 원문이 없다.
- [ ] 관리자가 아닌 사람이 `/api/admin/*`을 부르면 403.

---

## 8. 데모에서 옮기지 않는 것

| 데모에 있는 것 | 옮기지 않는 이유 | 대신 |
|---|---|---|
| 화면에서 사용자를 고르는 드롭다운 | 로그인이 없어서 만든 것 | 사내 로그인 |
| `config/users.json` (사용자 목록 파일) | 데모용 | 사내 인사·권한 시스템 |
| 웹이 `shared/` 파일을 직접 읽는 것 | NestJS는 그 파일을 못 읽는다 | Main의 HTTP 주소 (1번 표) |
| "개발 라우터"(Main이 없을 때 웹이 agent를 직접 부름) | 데모 편의 기능 | 만들지 않는다. Main이 없으면 503 |
| 포트 8000 고정, `127.0.0.1` 바인딩 | 한 컴퓨터 데모 | 사내 배포 규칙 |

---

## 9. 순서와 끝난 조건

| 순서 | 할 일 | 끝난 것을 어떻게 아나 |
|---|---|---|
| 1 | Main 담당자와 1번 표(주소)와 2번(타입)을 확정한다 | 둘 다 같은 문서를 본다 |
| 2 | Main의 **가짜 서버**를 만든다 (고정된 JSON을 돌려준다) | 가짜 서버로 화면이 끝까지 돈다 |
| 3 | 4번대로 백엔드를 만든다 | 7번의 테스트 여섯 개가 통과한다 |
| 4 | 5번대로 화면을 만든다 | 질문 → 진행 상태 → 답이 보인다. 새로고침해도 이어받는다 |
| 5 | 사내 로그인을 붙인다 | 다른 사람으로 로그인하면 남의 답이 안 보인다 |
| 6 | 진짜 Main에 붙인다 | 주소만 바꿨다. 코드는 안 바꿨다 |
| 7 | 사내 프록시 뒤에서 5분짜리 질문을 해 본다 | 중간에 끊기지 않는다 |

7번을 꼭 한다. 로컬에서는 되는데 프록시 뒤에서만 끊기는 문제가 실제로 있었다(버그 B42).

---

## 10. AI 코딩 도구에게 시킬 때

> `apply_guide/06_split_repos_easy.md`의 1번·7번과 `07_nestjs_web.md`를 읽어. 나는 웹 담당이야.
> 먼저 이 저장소의 기존 코드를 읽고, "먼저 읽을 것"의 일곱 가지 중 이미 있는 것을 알려 줘. 있는 것은 그대로 쓸 거야.
> 키·토큰 같은 비밀 값은 기존 시스템이 관리하는 방식을 따라. `.env`에 새 키를 만들지 마.
> DB는 지금 있는 사내 스키마를 그대로 따라. 테이블이나 컬럼을 만들거나 바꾸지 마. 넣을 자리가 없으면 멈추고 나에게 물어봐.
> 9번 표의 1번 줄부터 해. 한 줄씩만 해. 시작하기 전에 계획을 짧게 써서 보여 줘.
> 2번의 타입 이름과 칸 이름은 바꾸지 마. 사내 로그인 방식은 나에게 물어봐.
> 한 줄이 끝나면 "끝난 것을 어떻게 아나"를 직접 확인하고 결과를 말해 줘.

AI가 지킬 것:

1. Main을 부르는 코드는 `main-client.service.ts`에만 쓴다.
2. 사용자 번호·부서를 요청 본문에서 읽지 않는다. `@CurrentUser()`에서만 읽는다.
3. 오류 원문을 브라우저에 보내지 않는다.
4. 웹에서 LLM이나 업무 데이터베이스를 부르지 않는다.
5. 모르는 것(사내 로그인, 배포 방식, 프록시 설정)은 지어내지 말고 묻는다.
6. DB 스키마를 바꾸지 않는다. 테이블·컬럼을 만들지 않는다. 마이그레이션을 만들지 않는다. 있는 스키마에 맞춘다.
