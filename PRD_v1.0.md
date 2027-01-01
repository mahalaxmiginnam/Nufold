Product Requirements Document: Nufold v1.0


1. Product Overview

• App Name: Nufold (Nu = "You" in Telugu + fold = unfolding your reality)
• Tagline: Your vision. Your reality. Unfolding.
• Platforms: Android, iOS, and Web (Single codebase via Python + Flet)
• Core Value Proposition: An all-in-one visual manifestation and life-execution platform where users design aesthetic vision boards across the 8 Aspects of Life, import inspiration from Pinterest, Instagram, and Canva, attach voice affirmations and calendar deadlines, and execute daily through a Habit Tracker, Goal Tracker, and Bucket List.

2. Tech Stack Architecture (100% Python)

• Cross-Platform Frontend: Flet (Flutter engine for Python) supporting Android, iOS, and Web.
• Backend API & Integrations: FastAPI (OAuth callbacks, Pinterest/Instagram/Canva API proxies, .ics calendar generation, and cron jobs).
• Media & Export Engine: Pillow (PIL) for 4K wallpaper rendering + rembg for one-click sticker background removal.
• Database, Auth & Storage: Supabase (PostgreSQL with JSONB for canvas states, Supabase Auth, S3-compatible Storage Buckets).
• Push Notifications: Firebase Cloud Messaging (firebase-admin Python SDK).

3. Core Functional Modules


3.1 The 8 Aspects of Life Framework (Wheel of Life)

Every board, goal, habit, and bucket-list item is categorized into 8 Core Life Pillars (color-coded for visual clarity):
1. Career & Work
2. Finance & Wealth
3. Health & Fitness
4. Relationships & Love
5. Personal Growth & Learning
6. Mindfulness & Spirituality
7. Fun, Travel & Adventure
8. Environment & Lifestyle
• Wheel of Life Radar View: Interactive visual chart showing balance across all 8 aspects based on active goals and habit completion rates.

3.2 Interactive Vision Board Canvas

• Freeform Collage Builder: Drag-and-drop, pinch-to-zoom, rotate, crop, and layer (z-index) photos, text affirmations, stickers, and goal cards.
• Aspect Filtering: View a master year board or filter boards by any of the 8 Aspects of Life.
• Voice Affirmation Pins: Attach recorded microphone audio memos to any image on the board; tap to hear your own intention.
• 4K Lock-Screen & Widget Export: Export boards in phone-matched aspect ratios (9:16, 19.5:9) via FastAPI + Pillow.

3.3 Third-Party Integrations (Pinterest, Instagram, Canva)

• Pinterest Integration (Pinterest API v5):
	• Connect Pinterest via OAuth 2.0 in FastAPI.
	• Browse existing Pinterest boards and import aesthetic pins directly onto the Nufold canvas without manual downloading.
• Instagram Integration (Instagram Basic Display / Graph API & Share Sheet):
	• Import saved/public aesthetic photos from connected creator accounts.
	• Native Share Target: Register Nufold in Android intent-filter and iOS Share Extension so users can tap "Share to Nufold" from any Instagram post or browser image.
	• One-Tap Story Export: Export Nufold boards formatted for Instagram Stories (1080x1920) with subtle branding.
• Canva Integration (Canva Connect API):
	• Import custom-designed templates, collages, or typography graphics directly from a user's Canva account into Nufold.
	• "Edit in Canva" deep-link button to open a design in Canva and sync the updated asset back to Supabase.

3.4 Goal Tracker & Bucket List

• Goal Tracker:
	• Break any vision board card into an actionable Goal tied to one of the 8 Aspects of Life.
	• Includes Sub-tasks / Milestones, Progress Bar (0–100%), Target Date, and Status (Not Started, In Progress, Manifested).
• Bucket List:
	• Dedicated life-experiences list (e.g., "See Northern Lights", "Run a Half Marathon") tagged by Life Aspect, estimated budget, and target year.
	• One-tap "Pin to Vision Board" converts any bucket-list item into a visual card on the canvas, and marking it complete stamps it with a "Manifested" badge.

3.5 Multi-View Habit Tracker & Calendar

• Habit Engine: Link daily/recurring habits directly to a Goal (e.g., Goal: Run 5K -> Habit: Run 2km 3x/week). Includes streak counters and grace days.
• 4 Calendar Views:
	• Daily View: Today's check-in list for habits, scheduled goal milestones, and morning voice affirmation playback.
	• Weekly View: 7-day habit consistency grid + upcoming weekly deadlines.
	• Monthly View: Color-coded heatmap calendar showing habit streaks and milestone dates across all 8 aspects.
	• Yearly View: 365-day contribution pixel grid ("Year in Pixels") visualizing overall consistency across the entire year.
• Device Calendar Sync: Two-way sync via native device calendar permissions or auto-generated .ics feeds so deadlines appear in Google Calendar and Apple Calendar.

4. Complete Device Permissions Matrix (Android, iOS, Web)

All permissions follow Just-in-Time (JIT) Prompting—requested only when the user triggers the specific feature.

Permission Category	Android (AndroidManifest.xml)	iOS (Info.plist)	Web Behavior	Feature Usage
Camera
	CAMERA	NSCameraUsageDescription	Browser getUserMedia	Snap real-time photos for vision boards & habit check-ins
Gallery / Photos
	READ_MEDIA_IMAGES (API 33+) / READ_EXTERNAL_STORAGE	NSPhotoLibraryUsageDescription & NSPhotoLibraryAddUsageDescription	<input type="file" accept="image/*">	Pick personal photos & save exported 4K wallpapers
File Storage
	WRITE_EXTERNAL_STORAGE (legacy) / Scoped Storage	UIFileSharingEnabled	Browser Download API	Export/import board backups, .ics files, and high-res PNGs/PDFs
Microphone
	RECORD_AUDIO	NSMicrophoneUsageDescription	Browser MediaRecorder	Record spoken affirmations attached to vision board cards
Calendar
	READ_CALENDAR, WRITE_CALENDAR	NSCalendarsUsageDescription	.ics file download / OAuth sync	Sync goal target dates, bucket list trips, & habit reminders
Notifications
	POST_NOTIFICATIONS (API 33+), SCHEDULE_EXACT_ALARM	UNUserNotificationCenter	Web Push API	Daily affirmation alerts, habit streaks, & goal countdowns
Network / Internet
	INTERNET, ACCESS_NETWORK_STATE	Default allowed	Default allowed	Cloud sync, Supabase storage, & Pinterest/Instagram/Canva APIs
Biometrics (Optional)
	USE_BIOMETRIC	NSFaceIDUsageDescription	WebAuthn (optional)	Optional app lock for personal goals & voice journals


5. Database Schema (Supabase PostgreSQL)

• users: id, email, full_name, avatar_url, fcm_token, connected_oauth (JSONB: Pinterest, Instagram, Canva tokens)
• life_aspects: id, name (1–8), color_hex, icon_name
• boards: id, user_id, aspect_id (nullable for Master Board), title, aspect_ratio, canvas_json (JSONB)
• goals: id, user_id, aspect_id, board_element_id (nullable), title, progress_pct, target_date, status
• goal_milestones: id, goal_id, title, is_completed, due_date
• habits: id, user_id, goal_id (nullable), aspect_id, title, frequency_type (daily, weekly, custom), reminder_time, current_streak
• habit_logs: id, habit_id, log_date, completed (Boolean)
• bucket_list: id, user_id, aspect_id, title, image_url, target_year, is_manifested, manifested_date

6. Phased Development Roadmap

• Phase 1 — Foundation & Canvas (Week 1):
	• Setup Flet app shell, Supabase Auth, and the 8 Aspects of Life data model.
	• Build core drag-and-drop Vision Board canvas + Camera, Gallery, Storage, and Microphone permissions.
• Phase 2 — Trackers & Calendars (Week 2):
	• Build Goal Tracker, Bucket List, and Habit Tracker with Daily, Weekly, Monthly, and Yearly calendar views.
	• Enable Device Calendar sync + Push Notifications (firebase-admin).
• Phase 3 — Third-Party Integrations (Week 3):
	• Implement OAuth flows in FastAPI for Pinterest, Canva, and Instagram photo imports + native mobile Share Sheet target.
• Phase 4 — Polish, 4K Export & Store Release (Week 4):
	• Add Pillow 4K lock-screen wallpaper generator, rembg sticker cutout tool, and package builds via flet build apk, flet build ipa, and flet build web.