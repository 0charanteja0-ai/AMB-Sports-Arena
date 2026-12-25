# AMB Sports Arena 🏸🏊

A modern, responsive sports facility booking web application built using **Python, Flask, SQLite, HTML, CSS, and JavaScript**.

This project is an independent portfolio demonstration inspired by sports facility management and booking workflows.

## 🌟 Features

### User Features
- User registration and login
- Secure password hashing
- Customer dashboard
- Swimming booking requests
- Badminton booking requests
- Booking history and status tracking
- Responsive user interface

### Admin Features
- Admin dashboard
- View all booking requests
- Approve, reject, or update booking requests
- View customer booking information
- Badminton court assignment
- Booking statistics

## 🏊 Sports and Services

### Swimming
- Monthly membership
- 15-day membership
- Training and non-training options
- 7-visit punch card
- Morning and evening sessions

### Badminton
- Monthly membership
- Hourly court booking
- Kids coaching
- Court availability management
- Two-court booking support

## 🛠️ Technologies Used

| Technology | Purpose |
|---|---|
| Python | Backend programming |
| Flask | Web framework |
| SQLite | Database |
| HTML5 | Page structure |
| CSS3 | Styling and responsive design |
| JavaScript | Frontend interactions |
| Git & GitHub | Version control |

## 📁 Project Structure

```text
AMB_SPORTS_ARENA/
│
├── app.py
├── requirements.txt
├── .gitignore
│
├── instance/
│   └── amb_sports.db
│
├── static/
│   ├── css/
│   │   └── style.css
│   └── js/
│       └── script.js
│
└── templates/
    ├── index.html
    ├── login.html
    ├── signup.html
    ├── dashboard.html
    ├── booking.html
    └── admin.html
```

## 🚀 Run Locally

### 1. Clone the repository

```bash
git clone https://github.com/0charanteja0-ai/AMB-Sports-Arena.git
```

### 2. Open the project folder

```bash
cd AMB-Sports-Arena
```

### 3. Create a virtual environment

```bash
python -m venv venv
```

### 4. Activate the virtual environment

**Windows PowerShell:**

```powershell
.\venv\Scripts\Activate.ps1
```

### 5. Install dependencies

```bash
pip install -r requirements.txt
```

### 6. Run the application

```bash
python app.py
```

### 7. Open in your browser

```text
http://127.0.0.1:5000
```

## 🔐 Admin Setup

The application includes an admin account setup command.

```bash
python app.py make-admin your-email@example.com
```

Replace the email with the account you want to promote to admin.

## 🎯 Project Objective

The objective of this project is to demonstrate how a sports facility can manage customer registrations, booking requests, court allocation, and booking approvals through a web-based application.

## 👨‍💻 Developer

**Charan Teja**

B.Tech – Computer Science and Engineering (AI & ML)

SRM University AP

GitHub: [@0charanteja0-ai](https://github.com/0charanteja0-ai)

## ⚠️ Disclaimer

This is an independent portfolio demonstration project. It is not the official website or booking platform of AMB Sports Arena. It is not affiliated with or endorsed by the facility.

---

⭐ If you find this project interesting, feel free to explore the repository!
