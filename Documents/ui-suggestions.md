# Interface suggestions, from a comparison with Andy's screen

Written 7 December 2026. It compares our interface (Implementation B, Angular, as it stands
on `sql_agent/final/dev`) with the screenshot Andy shared of his, taken on an empty chat. The
comparison is of that one screen, so anything his interface does elsewhere is not judged here.

Each suggestion is marked **quick** (about an hour or two, interface only) or **larger** (a
day or more, or it needs a service change or a decision first). Only the first item below is
built. The rest wait for a yes, one by one.

## Already done

**The profile entry is at the bottom-left of the sidebar.** Avatar and name, opening a menu
upward with Settings, Usage, Admin (admins only) and Log out. On the collapsed rail it is the
avatar alone, and on a phone it sits at the foot of the drawer. The chat header no longer
carries the avatar. The account and admin pages have no sidebar, so there it stays in the
header. One fix came with it: on a phone, Escape inside a menu now closes only the menu,
where it used to close the drawer too.

## The two screens side by side

| Part | Andy's | Ours | Verdict |
|---|---|---|---|
| Top-level navigation | Four tabs centred in a full-width bar: Chat, Schema, Usage, Configure | No tabs. Usage and settings are behind the profile menu, the admin console is its own page | His shows at a glance what the tool has. Ours keeps the bar for the conversation's title and the connection status |
| Schema | A tab of its own | Nothing. The service has `/api/schema` and `/api/definitions`, and the interface never shows them | **A gap in ours** |
| Empty chat | One large centred heading, "Ask your data anything.", with the question box directly under it | A left-aligned heading, two paragraphs, three example questions, and the question box pinned to the bottom of the screen | His is faster to read and the box is where the eye lands. Our examples are worth keeping |
| Placeholder | "Ask about patients, conditions, costs…" | "Ask a question about the data" | His says what can be asked |
| Under the question box | Approval mode ("Manual") on the left, provider and model on the right | Model and effort pickers inside the box, and a line that questions and results go to the Anthropic API | Ours already shows the model, and adds effort. Approval is a feature we do not have |
| Sidebar | New chat and a flat list, each row with a menu | New chat, search, Pinned, Recents and All chats by month, each row with pin, rename and delete, a rail when collapsed | Ours does more. Keep it |
| Who is signed in | Photo, name, and "Telligen · Admin" beneath, at the bottom-left | Initials and name at the bottom-left (after this change). The role is inside the menu | Now alike. His shows the role without a click |
| Theme | Two buttons, sun and moon, both visible | One button that steps through System, Light and Dark | His shows the choices. Ours has a third, following the system |
| Name | "SQL Harness" | "Patient data questions", in the sidebar, the header and the browser tab, whichever dataset is active | Ours is wrong when the UM dataset is active: UM holds cases, not patients |
| Connection and data date | Not shown | "Connected · Synthea patient records, as of 2026-08-16" under the title | Ours. Keep it: relative dates count back from that date |

Things ours has that the screenshot does not show, and that should stay: example questions
per dataset, the steps panel, citations that open the SQL, the effort picker, the note about
where data is sent, search and pinning.

## Suggestions, in priority order

### 1. A Schema page: tables, columns and shared definitions — larger

The largest real difference. People cannot see what the data holds or what "diabetic
patient" means here without asking the agent. A page listing each table with what one row
is, its readable columns and the values a coded column can take, and each shared definition
with its meaning and whether it is confirmed or still assumed, answers both, and makes the
"assumed, not yet confirmed" status visible before a question is asked.

- The service already returns both (`/api/schema`, `/api/definitions`), for the active dataset. It does not return row counts; adding them would be a small service change.
- Blocked identity columns are already left out of what the service returns, and must stay out.
- Work: a lazy-loaded page, a link to reach it, tests, a phone layout. About a day.

### 2. Centre the question box on an empty chat — quick

Put a short heading and the question box together in the middle of an empty chat, with the
example questions as a row under the box, and move to the bottom-pinned box once the first
question is asked. Cut the two paragraphs to one line. This is the change that makes ours
read like his at first sight, and it keeps our examples.

### 3. A name that fits both datasets — quick

Replace "Patient data questions" with a dataset-neutral name in the sidebar, the header and
the browser tab, or take the name from the active dataset. A decision is needed on the name
itself. Andy's is "SQL Harness".

### 4. Say what can be asked in the placeholder — quick

A placeholder per dataset, such as "Ask about patients, conditions, visits, costs…" for
Synthea and "Ask about reviews, approvals, denials, savings…" for UM. It needs one new field
on each dataset in the service's registry, or the text can be built from the examples.

### 5. Show the role under the name in the sidebar — quick

A second, smaller line under the name: "Admin" for admins, the email for everyone else. We
have no organisation to show; adding one would be a schema change and is not suggested.

### 6. Reach Schema and Usage without the profile menu — quick, after item 1

Andy's tabs make Schema and Usage one click away. Without rebuilding our header into tabs,
two links at the foot of the sidebar above the profile entry would do the same. Only worth
doing once the Schema page exists.

### 7. Show the theme choices instead of stepping through them — quick

Replace the single stepping button with a three-part control (System, Light, Dark), as the
account page's Preferences already has. Low value: the setting is changed rarely.

### 8. Top tabs like his — larger

Move to a full-width bar with Chat, Schema, Usage and Configure. It would match his layout,
at the cost of the conversation title and connection line, which would need a new home, and
of reworking the phone layout and the page shell that the account and admin pages share. I
would do items 1 and 6 first and see whether this is still wanted.

### 9. An approval mode: see the SQL and say yes before it runs — larger, needs a decision

His question box shows "Approval: Manual". Ours runs each query at once, behind the
read-only connection, the authorizer and the validator, and shows the SQL in the steps panel
as it happens. Asking first would mean pausing the agent between a tool call and its
execution, a new event and a new request in the stream, a waiting state for the conversation
and a time limit on it. It is a real feature, and the right one if reviewers must approve
queries on protected data, but it changes the agent loop, so it would need its own design
and a re-run of the evaluation. Not suggested before the final demo.

### 10. Show a new chat in the list at once — quick

His list shows "New chat" as soon as one is started. Ours adds a conversation when its first
answer is stored. Small, and it would need a rule for chats that are abandoned empty.

### 11. A photo for the avatar — larger

Initials are enough for now. A photo would come from Google sign-in, which means storing its
address (a schema change) and allowing images from Google in the page's content rules.

## What I would do, and in what order

Items 2, 3 and 4 together, for the first impression, then item 1, then 5 and 6. That is
about two days. Items 8, 9 and 11 I would leave.
