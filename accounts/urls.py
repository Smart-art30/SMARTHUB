
from django.urls import path
from . import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('register/', views.register_view, name='register'),
    path(
        'dashboard-redirect/',
        views.dashboard_redirect,
        name='dashboard_redirect'
    ),

    # User profile
    path(
        'users/<str:username>/',
        views.user_profile,
        name='user_profile'
    ),
]
