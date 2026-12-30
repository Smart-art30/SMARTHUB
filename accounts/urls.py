from django.urls import path
from . import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('register/', views.register_view, name='register'),
    path('dashboard-redirect/', views.dashboard_redirect, name='dashboard_redirect'),
    path('users/<str:username>/', views.user_profile, name='user_profile'),

    # Superadmin user management
    path('superadmin/users/', views.superadmin_user_list, name='superadmin_user_list'),
    path('superadmin/users/add/', views.superadmin_user_add, name='superadmin_user_add'),
    path('superadmin/users/<int:user_id>/edit/', views.superadmin_user_edit, name='superadmin_user_edit'),
    path('superadmin/users/<int:user_id>/toggle-status/', views.superadmin_user_toggle_status, name='superadmin_user_toggle_status'),
]